"""画面と API。計算と保存は kakeibo の各モジュールに任せ、ここは受け渡しだけを行う。"""

import mimetypes
import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import asdict
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from kakeibo.accounts import add_account, list_accounts, update_account
from kakeibo.backup import backup_dir, create_backup, list_backups, restore_backup
from kakeibo.commute import (
    CommuteRoute,
    create_commute_slips,
    delete_route,
    list_routes,
    save_route,
)
from kakeibo.dates import is_usual_date, parse_date, parse_dates, short_date
from kakeibo.db import connect
from kakeibo.ledger import account_ledger, note_suggestions
from kakeibo.months import (
    create_first_month,
    create_next_month,
    delete_last_month,
    get_opening,
    list_months,
    set_opening,
)
from kakeibo.payslips import (
    BASE_PAY,
    KIND_NAMES,
    SECTIONS,
    add_item,
    delete_item,
    delete_payslip,
    has_duplicate_slip,
    list_items,
    list_payslips,
    save_payslip,
    update_item,
)
from kakeibo.recurring import (
    RecurringEntry,
    delete_recurring,
    list_recurring,
    save_recurring,
)
from kakeibo.slips import (
    Line,
    Slip,
    SlipError,
    create_slip,
    delete_slip,
    list_slips,
    update_slip,
)
from kakeibo.subscriptions import (
    STATUS_NAMES,
    Subscription,
    active_totals,
    delete_subscription,
    list_subscriptions,
    mark_paid,
    save_subscription,
)
from kakeibo.summary import overview_footer, overview_rows, summarize_month, summarize_months

HERE = Path(__file__).parent

# Windows では、レジストリの設定によって .js が text/plain として送られ、
# ブラウザが実行を拒むことがある。ここで固定する。
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")

# 'self' だけを許すと、ブラウザは外部のサーバーと一切通信しない。
CONTENT_SECURITY_POLICY = "default-src 'self'; frame-ancestors 'none'; form-action 'self'"

CATEGORY_NAMES = {"expense": "費用", "income": "収益", "asset": "資産", "liability": "負債"}

Amount = Annotated[int, Field(ge=0, le=999_999_999_999)]
Balance = Annotated[int, Field(ge=-999_999_999_999, le=999_999_999_999)]


class LineIn(BaseModel):
    debit_code: int | None = None
    debit_note: str = ""
    debit_amount: Amount | None = None
    credit_amount: Amount | None = None
    credit_note: str = ""
    credit_code: int | None = None


class SlipIn(BaseModel):
    date: str
    lines: Annotated[list[LineIn], Field(min_length=1, max_length=100)]
    confirm: bool = True


class OpeningIn(BaseModel):
    yymm: Annotated[str, Field(pattern=r"^[0-9]{2}(0[1-9]|1[0-2])$")]
    balances: dict[int, Balance]


class NewAccountIn(BaseModel):
    name: str
    category: Literal["expense", "income", "asset", "liability"]
    input_key: str = ""


class AccountIn(BaseModel):
    name: str
    input_key: str = ""
    sort_order: Annotated[int, Field(ge=0, le=1_000_000)]
    is_active: bool


class RecurringIn(BaseModel):
    debit_code: int
    debit_note: str = ""
    amount: Amount | None = None
    credit_note: str = ""
    credit_code: int
    is_active: bool = True


class PayslipIn(BaseModel):
    kind: Literal["salary", "bonus"]
    pay_date: str
    deposit_code: int
    items: dict[int, Balance]


class NewPayslipItemIn(BaseModel):
    section: Literal["taxable", "nontaxable", "deduction", "tax", "reference"]
    name: str
    sign: Literal[1, -1] = 1


class PayslipItemIn(BaseModel):
    name: str
    sort_order: Annotated[int, Field(ge=0, le=1_000_000)]
    is_active: bool


class RouteIn(BaseModel):
    name: str
    ic_fare: Amount | None = None
    card_fare: Amount | None = None
    ic_code: int | None = None
    card_code: int | None = None
    is_active: bool = True


class CommuteIn(BaseModel):
    route_id: int
    dates: str


class SubscriptionIn(BaseModel):
    service: str
    status: Literal["active", "cancelling", "ended"]
    genre: str = ""
    cycle_months: Annotated[int, Field(ge=1, le=120)]
    amount: Amount
    last_paid_on: date | None = None
    card_code: int | None = None
    note: str = ""
    renewal_unknown: bool = False


# グラフの線。色は並び順で決まる（style.css の --series-1 から 4）
CHART_SERIES = {
    "total_assets": "総資産",
    "total_assets_ex_gain": "総資産（含み益除く）",
    "cash_overview": "現金資産",
    "investment": "投信資産",
}
RANGES = {"12": "直近 12 か月", "36": "直近 36 か月", "all": "すべて"}


def format_signed(value: int | None) -> str:
    return "―" if value is None else f"{value:+,}" if value else "0"


def format_percent(value: float | None) -> str:
    return "―" if value is None else f"{value:.1%}"


def format_yen(value: int | None) -> str:
    return "" if value is None else f"{value:,}"


def round_yen(value: Fraction) -> str:
    """1 円未満を四捨五入する。"""
    return f"{int(value + Fraction(1, 2)):,}"


def month_title(yymm: str) -> str:
    return f"20{yymm[:2]}年{int(yymm[2:])}月"


def to_route(route: RouteIn, route_id: int | None = None) -> CommuteRoute:
    # 運賃のない側の支払元は使わないので、選ばれていなければもう一方と同じにする
    ic_code = route.ic_code if route.ic_code or route.ic_fare else route.card_code
    card_code = route.card_code if route.card_code or route.card_fare else route.ic_code
    if ic_code is None or card_code is None:
        raise ValueError("運賃の支払元を選んでください")
    return CommuteRoute(
        route.name, route.ic_fare or 0, route.card_fare or 0,
        ic_code, card_code, route.is_active, route_id,
    )


def slip_for_edit(slip: Slip) -> dict[str, Any]:
    """一覧の伝票を入力欄に戻すためのデータ。"""
    text = short_date(slip.slip_date)
    if parse_date(text, slip.yymm) != slip.slip_date:
        text = slip.slip_date.replace("-", "/")  # 年を省くと別の日になる場合
    return {"id": slip.id, "date": text, "lines": [asdict(line) for line in slip.lines]}


def create_app(db_path: Path) -> FastAPI:
    # 自動生成の API 説明ページは外部の部品を読み込むので使わない
    app = FastAPI(title="家計簿", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters.update(
        yen=format_yen, percent=format_percent, round_yen=round_yen, signed=format_signed, short_date=short_date, month_title=month_title
    )

    def get_conn() -> Iterator[sqlite3.Connection]:
        conn = connect(db_path)
        try:
            yield conn
        finally:
            conn.close()

    Conn = Annotated[sqlite3.Connection, Depends(get_conn)]

    # --- 安全のための共通処理 -------------------------------------------------

    @app.middleware("http")
    async def protect(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # 別のサイトを開いているとき、そのページがこのアプリへ書き込むのを防ぐ
        origin = request.headers.get("origin")
        if (
            request.method not in ("GET", "HEAD")
            and origin is not None
            and urlsplit(origin).netloc != request.headers.get("host")
        ):
            return JSONResponse({"message": "このアプリの画面から操作してください"}, 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        # 更新したのに古い画面や部品が使われるのを防ぐ
        response.headers["Cache-Control"] = "no-cache"
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.exception_handler(SlipError)
    @app.exception_handler(ValueError)
    async def show_message(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"message": str(exc)}, 422)

    @app.exception_handler(RequestValidationError)
    async def show_invalid(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"message": "入力の形式が正しくありません。金額と月を確認してください"}, 422)

    # --- 画面 -----------------------------------------------------------------

    def month_context(conn: sqlite3.Connection, yymm: str) -> dict[str, Any]:
        """記帳と月次に共通の材料。"""
        months = list_months(conn)
        if yymm not in months:
            raise HTTPException(404, f"月 {yymm} はまだ作られていません")
        i = months.index(yymm)
        slips = list_slips(conn, yymm)
        return {
            "yymm": yymm,
            "months": months,
            "prev_month": months[i - 1] if i > 0 else None,
            "next_month": months[i + 1] if i + 1 < len(months) else None,
            "slips": slips,
            "draft_count": sum(s.status == "draft" for s in slips),
            "names": {a.code: a.name for a in list_accounts(conn)},
            "is_usual_date": is_usual_date,
            "slip_for_edit": slip_for_edit,
        }

    @app.get("/")
    def home(conn: Conn) -> RedirectResponse:
        months = list_months(conn)
        return RedirectResponse(f"/months/{months[-1]}/entry" if months else "/opening")

    @app.get("/opening", response_class=HTMLResponse)
    def opening_page(request: Request, conn: Conn) -> Response:
        months = list_months(conn)
        return templates.TemplateResponse(
            request,
            "opening.html",
            {
                "first_month": months[0] if months else None,
                "yymm": months[-1] if months else None,
                "page": "opening",
                "suggested": f"{date.today():%y%m}",
                "accounts": [
                    a for a in list_accounts(conn) if a.category in ("asset", "liability")
                ],
                "opening": get_opening(conn),
                "category_names": CATEGORY_NAMES,
            },
        )

    def latest_month(conn: sqlite3.Connection) -> str | None:
        months = list_months(conn)
        return months[-1] if months else None

    @app.get("/master", response_class=HTMLResponse)
    def master_page(request: Request, conn: Conn) -> Response:
        accounts = [a for a in list_accounts(conn) if a.category != "carryover"]
        routes = list_routes(conn)
        return templates.TemplateResponse(
            request,
            "master.html",
            {
                "yymm": latest_month(conn),
                "page": "master",
                "accounts": accounts,
                "recurring": list_recurring(conn),
                "routes": routes,
                "payslip_items": list_items(conn),
                "section_names": SECTIONS,
                # 支払元の初期値は、最後に登録した経路と同じにする
                "default_ic": routes[-1].ic_code if routes else None,
                "default_card": routes[-1].card_code if routes else None,
                "category_names": CATEGORY_NAMES,
            },
        )

    @app.get("/overview", response_class=HTMLResponse)
    def overview_page(request: Request, conn: Conn, range: str = "all") -> Response:
        months = summarize_months(conn)
        rows = overview_rows(months)  # 表示を絞っても、前年同月比は隠れた月と比べる
        if range in ("12", "36"):
            rows = rows[-int(range):]
        shown = [r.month for r in rows]
        return templates.TemplateResponse(
            request,
            "overview.html",
            {
                "yymm": latest_month(conn),
                "page": "overview",
                "rows": rows,
                "footer": overview_footer(rows) if rows else None,
                "ranges": RANGES,
                "selected_range": range if range in RANGES else "all",
                "chart": {
                    "months": [f"{int(m.yymm[:2])}/{int(m.yymm[2:])}" for m in shown],
                    "titles": [month_title(m.yymm) for m in shown],
                    "series": [
                        {"name": name, "values": [getattr(m, item) for m in shown]}
                        for item, name in CHART_SERIES.items()
                    ],
                },
            },
        )

    @app.get("/subscriptions", response_class=HTMLResponse)
    def subscriptions_page(
        request: Request, conn: Conn, edit: int | None = None
    ) -> Response:
        subscriptions = list_subscriptions(conn)
        monthly, yearly = active_totals(subscriptions)
        editing = next((s for s in subscriptions if s.id == edit), None)
        used = {s.card_code for s in subscriptions}
        accounts = list_accounts(conn)
        return templates.TemplateResponse(
            request,
            "subscriptions.html",
            {
                "yymm": latest_month(conn),
                "page": "subscriptions",
                "subscriptions": subscriptions,
                "monthly_total": monthly,
                "yearly_total": yearly,
                "editing": editing,
                "today": date.today(),
                "status_names": STATUS_NAMES,
                "names": {a.code: a.name for a in accounts},
                "payers": [
                    (label, [
                        a for a in accounts
                        if a.category == category and (a.is_active or a.code in used)
                    ])
                    for category, label in (("liability", "カード"), ("asset", "口座"))
                ],
            },
        )

    @app.get("/balances", response_class=HTMLResponse)
    def balances_page(request: Request, conn: Conn) -> Response:
        yymm = latest_month(conn)
        active = {a.code for a in list_accounts(conn, active_only=True)}
        s = summarize_month(conn, yymm) if yymm else None
        return templates.TemplateResponse(
            request,
            "balances.html",
            {
                "yymm": yymm,
                "page": "balances",
                "s": s,
                "groups": [
                    (CATEGORY_NAMES[category], total, [
                        r for r in s.rows
                        if r.category == category and (r.closing or r.code in active)
                    ])
                    for category, total in (
                        ("asset", s.asset_total), ("liability", s.liability_total)
                    )
                ] if s else [],
            },
        )

    @app.get("/months/{yymm}/payslips", response_class=HTMLResponse)
    def payslips_page(request: Request, conn: Conn, yymm: str) -> Response:
        context = month_context(conn, yymm)
        history = [p for p in list_payslips(conn) if p.yymm <= yymm]
        items = list_items(conn)
        forms = []
        for kind, label in KIND_NAMES.items():
            same_kind = [p for p in history if p.kind == kind]
            current = next((p for p in same_kind if p.yymm == yymm), None)
            previous = next((p for p in reversed(same_kind) if p.yymm < yymm), None)
            # 使用停止の項目も、金額があれば出す。出さないと、保存したときに消えてしまう
            used = current.items if current else {}
            shown = [i for i in items if i.is_active or i.id in used]
            forms.append((kind, label, current, previous, shown))
        deposits = [p.deposit_code for p in history if p.deposit_code is not None]
        return templates.TemplateResponse(
            request,
            "payslips.html",
            {
                **context,
                "page": "payslips",
                "forms": forms,
                "sections": SECTIONS,
                "base_pay": BASE_PAY,
                "default_deposit": deposits[-1] if deposits else None,
                "accounts": [
                    a for a in list_accounts(conn)
                    if a.category == "asset" and (a.is_active or a.code in deposits)
                ],
            },
        )

    @app.get("/backup", response_class=HTMLResponse)
    def backup_page(request: Request, conn: Conn) -> Response:
        return templates.TemplateResponse(
            request,
            "backup.html",
            {
                "yymm": latest_month(conn),
                "page": "backup",
                "backups": list_backups(db_path),
                "folder": backup_dir(db_path),
            },
        )

    @app.get("/months/{yymm}/entry", response_class=HTMLResponse)
    def entry_page(request: Request, conn: Conn, yymm: str) -> Response:
        context = month_context(conn, yymm)
        # 日付の初期値：今月なら今日、過去の月なら最後の伝票の日付
        today = date.today()
        dates = [s.slip_date for s in context["slips"]]
        if f"{today:%y%m}" == yymm:
            first_date = today.isoformat()
        else:
            first_date = dates[-1] if dates else f"20{yymm[:2]}-{yymm[2:]}-01"
        return templates.TemplateResponse(
            request, "entry.html", {
                **context,
                "page": "entry",
                "first_date": first_date,
                "routes": [r for r in list_routes(conn) if r.is_active],
            },
        )

    @app.get("/months/{yymm}/slips", response_class=HTMLResponse)
    def slips_fragment(request: Request, conn: Conn, yymm: str) -> Response:
        """記帳のたびに差し替える、仕訳一覧の部分だけの HTML。"""
        return templates.TemplateResponse(
            request, "_slips.html", {**month_context(conn, yymm), "editable": True}
        )

    @app.get("/months/{yymm}", response_class=HTMLResponse)
    def month_page(
        request: Request, conn: Conn, yymm: str, account: str | None = None, created: bool = False
    ) -> Response:
        context = month_context(conn, yymm)
        summary = summarize_month(conn, yymm)
        active = {a.code for a in list_accounts(conn, active_only=True)}
        shown = [
            r for r in summary.rows
            if r.code in active or r.opening or r.debit or r.credit
        ]
        balances = [r for r in shown if r.category in ("asset", "liability")]
        # 指定がなければ、当月に最も動きのあった口座を出す
        selected = next(
            (r for r in balances if str(r.code) == account),
            max(balances, key=lambda r: r.debit + r.credit, default=None),
        )
        return templates.TemplateResponse(
            request,
            "month.html",
            {
                **context,
                "page": "month",
                "created": created,
                "can_delete": len(context["months"]) > 1
                and context["next_month"] is None
                and not context["slips"],
                "s": summary,
                "groups": [
                    (label, [r for r in shown if r.category == category])
                    for category, label in CATEGORY_NAMES.items()
                ],
                "balances": balances,
                "selected": selected,
                "ledger": account_ledger(
                    conn, selected.code, selected.category, yymm, selected.opening
                ) if selected else [],
            },
        )

    @app.post("/months/next")
    def next_month(conn: Conn) -> RedirectResponse:
        # 303 は「次は GET で開く」という指示。再読み込みで二重に作られるのを防ぐ
        return RedirectResponse(f"/months/{create_next_month(conn)}?created=1", 303)

    # --- API（画面の JavaScript から呼ぶ）--------------------------------------

    @app.get("/api/entry-data")
    def entry_data(conn: Conn) -> dict[str, Any]:
        return {
            # 繰越は開始残高でしか使えないので、候補に出さない
            "accounts": [asdict(a) for a in list_accounts(conn) if a.category != "carryover"],
            "notes": [asdict(n) for n in note_suggestions(conn)],
        }

    def to_lines(conn: sqlite3.Connection, slip: SlipIn) -> list[Line]:
        known = {a.code for a in list_accounts(conn)}
        lines = [
            Line(
                line.debit_code, line.debit_note.strip(), line.debit_amount,
                line.credit_amount, line.credit_note.strip(), line.credit_code,
            )
            for line in slip.lines
        ]
        for line in lines:
            for code in (line.debit_code, line.credit_code):
                if code is not None and code not in known:
                    raise SlipError(f"科目が見つかりません（番号 {code}）")
        return lines

    def saved(slip_id: int, slip_date: str, yymm: str) -> dict[str, Any]:
        notice = "" if is_usual_date(slip_date, yymm) else (
            f"日付 {short_date(slip_date)} は {month_title(yymm)}の外です。"
            "正しければこのままで構いません"
        )
        return {"id": slip_id, "date": short_date(slip_date), "notice": notice}

    @app.post("/api/months/{yymm}/slips")
    def post_slip(conn: Conn, yymm: str, slip: SlipIn) -> dict[str, Any]:
        if yymm not in list_months(conn):
            raise HTTPException(404, f"月 {yymm} はまだ作られていません")
        slip_date = parse_date(slip.date, yymm)
        slip_id = create_slip(conn, yymm, slip_date, to_lines(conn, slip), confirm=slip.confirm)
        return saved(slip_id, slip_date, yymm)

    @app.put("/api/slips/{slip_id}")
    def put_slip(conn: Conn, slip_id: int, slip: SlipIn) -> dict[str, Any]:
        row = conn.execute("SELECT yymm FROM slip WHERE id = ?", (slip_id,)).fetchone()
        if row is None:
            raise SlipError("この伝票はすでに削除されています")
        slip_date = parse_date(slip.date, row["yymm"])
        update_slip(conn, slip_id, slip_date, to_lines(conn, slip), confirm=slip.confirm)
        return saved(slip_id, slip_date, row["yymm"])

    @app.delete("/api/slips/{slip_id}")
    def remove_slip(conn: Conn, slip_id: int) -> dict[str, Any]:
        delete_slip(conn, slip_id)
        return {"id": slip_id}

    @app.put("/api/opening")
    def put_opening(conn: Conn, opening: OpeningIn) -> dict[str, str]:
        if list_months(conn):
            set_opening(conn, opening.balances)
        else:
            create_first_month(conn, opening.yymm, opening.balances)
        return {"next": "/"}

    @app.put("/api/months/{yymm}/payslips")
    def put_payslip(conn: Conn, yymm: str, payslip: PayslipIn) -> dict[str, str]:
        if yymm not in list_months(conn):
            raise HTTPException(404, f"月 {yymm} はまだ作られていません")
        if not any(payslip.items.values()):
            raise ValueError("金額がまだ入力されていません")
        payslip_id = save_payslip(
            conn, yymm, payslip.kind, parse_date(payslip.pay_date, yymm),
            payslip.items, payslip.deposit_code,
        )
        message = f"{KIND_NAMES[payslip.kind]}明細を保存し、伝票の金額を手取りに合わせました。"
        if has_duplicate_slip(conn, payslip_id):
            message += (
                "同じ金額の入金が手入力でも記帳されています。二重なら、記帳の画面で消してください"
            )
        return {"message": message}

    @app.delete("/api/payslips/{payslip_id}")
    def remove_payslip(conn: Conn, payslip_id: int) -> dict[str, str]:
        delete_payslip(conn, payslip_id)
        return {"message": "明細と、その伝票を削除しました"}

    @app.post("/api/payslip-items")
    def post_payslip_item(conn: Conn, item: NewPayslipItemIn) -> dict[str, str]:
        add_item(conn, item.section, item.name, item.sign)
        return {"message": f"「{item.name.strip()}」を追加しました。給与明細の画面から使えます"}

    @app.put("/api/payslip-items/{item_id}")
    def put_payslip_item(conn: Conn, item_id: int, item: PayslipItemIn) -> dict[str, str]:
        update_item(conn, item_id, **item.model_dump())
        return {"message": f"「{item.name.strip()}」を保存しました"}

    @app.delete("/api/payslip-items/{item_id}")
    def remove_payslip_item(conn: Conn, item_id: int) -> dict[str, str]:
        delete_item(conn, item_id)
        return {"message": "給与明細の項目を削除しました"}

    @app.delete("/api/months/{yymm}")
    def remove_month(conn: Conn, yymm: str) -> dict[str, str]:
        delete_last_month(conn, yymm)
        return {"message": f"{month_title(yymm)}を削除しました"}

    @app.post("/api/accounts")
    def post_account(conn: Conn, account: NewAccountIn) -> dict[str, Any]:
        code = add_account(conn, account.name, account.category, account.input_key)
        return {"message": f"「{account.name.strip()}」を追加しました", "code": code}

    @app.put("/api/accounts/{code}")
    def put_account(conn: Conn, code: int, account: AccountIn) -> dict[str, str]:
        update_account(conn, code, **account.model_dump())
        return {"message": f"「{account.name.strip()}」を保存しました"}

    @app.post("/api/recurring")
    def post_recurring(conn: Conn, entry: RecurringIn) -> dict[str, str]:
        save_recurring(conn, RecurringEntry(**entry.model_dump()))
        return {"message": "定型仕訳を追加しました。次に翌月を作成したときから入ります"}

    @app.put("/api/recurring/{entry_id}")
    def put_recurring(conn: Conn, entry_id: int, entry: RecurringIn) -> dict[str, str]:
        save_recurring(conn, RecurringEntry(**entry.model_dump(), id=entry_id))
        return {"message": "定型仕訳を保存しました。次に翌月を作成したときから変わります"}

    @app.delete("/api/recurring/{entry_id}")
    def remove_recurring(conn: Conn, entry_id: int) -> dict[str, str]:
        delete_recurring(conn, entry_id)
        return {"message": "定型仕訳を削除しました"}

    @app.post("/api/routes")
    def post_route(conn: Conn, route: RouteIn) -> dict[str, str]:
        save_route(conn, to_route(route))
        return {"message": "通勤経路を追加しました。記帳の画面から使えます"}

    @app.put("/api/routes/{route_id}")
    def put_route(conn: Conn, route_id: int, route: RouteIn) -> dict[str, str]:
        save_route(conn, to_route(route, route_id))
        return {"message": "通勤経路を保存しました。作成済みの伝票は変わりません"}

    @app.delete("/api/routes/{route_id}")
    def remove_route(conn: Conn, route_id: int) -> dict[str, str]:
        delete_route(conn, route_id)
        return {"message": "通勤経路を削除しました"}

    @app.post("/api/months/{yymm}/commutes")
    def post_commutes(conn: Conn, yymm: str, commute: CommuteIn) -> dict[str, str]:
        if yymm not in list_months(conn):
            raise HTTPException(404, f"月 {yymm} はまだ作られていません")
        dates = parse_dates(commute.dates, yymm)
        existing = create_commute_slips(conn, yymm, commute.route_id, dates)
        message = f"通勤を {len(dates)} 日分記帳しました（{'、'.join(map(short_date, dates))}）。"
        if existing:
            message += (
                f"{'、'.join(map(short_date, existing))} には通勤がすでにありました。"
                "二重なら片方を消してください"
            )
        elif outside := [d for d in dates if not is_usual_date(d, yymm)]:
            message += f"{'、'.join(map(short_date, outside))} は {month_title(yymm)}の外です"
        return {"message": message}

    @app.post("/api/subscriptions")
    def post_subscription(conn: Conn, s: SubscriptionIn) -> dict[str, str]:
        save_subscription(conn, Subscription(**s.model_dump()))
        return {"message": f"「{s.service.strip()}」を追加しました"}

    @app.put("/api/subscriptions/{subscription_id}")
    def put_subscription(conn: Conn, subscription_id: int, s: SubscriptionIn) -> dict[str, str]:
        save_subscription(conn, Subscription(**s.model_dump(), id=subscription_id))
        return {"message": f"「{s.service.strip()}」を保存しました"}

    @app.delete("/api/subscriptions/{subscription_id}")
    def remove_subscription(conn: Conn, subscription_id: int) -> dict[str, str]:
        delete_subscription(conn, subscription_id)
        return {"message": "サブスクを削除しました"}

    @app.post("/api/subscriptions/{subscription_id}/paid")
    def post_paid(conn: Conn, subscription_id: int) -> dict[str, str]:
        paid = mark_paid(conn, subscription_id)
        return {"message": f"直近の支払日を {paid:%Y/%m/%d} に進めました"}

    @app.post("/api/backups")
    def post_backup() -> dict[str, str]:
        return {"message": f"{create_backup(db_path).name} を作りました"}

    @app.post("/api/backups/{name}/restore")
    def post_restore(name: str) -> dict[str, str]:
        restore_backup(db_path, name)
        return {"message": f"{name} の内容に戻しました。戻す前の状態も一覧に残っています"}

    return app
