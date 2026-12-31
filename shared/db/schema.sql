-- 家計簿記帳システム テーブル定義（SQLite 3.37 以上）
-- 言語に依存しない共通定義。各システムはこのファイルから自分の DB を作る。
-- 注意：外部キーは接続ごとに PRAGMA foreign_keys = ON を実行しないと効かない。
-- STRICT は、列の型に合わない値（金額に文字列など）を拒否する指定。

-- 定義の版。変えるときは番号を上げ、前の版の DB を直す migrate_<前>_to_<後>.sql も用意する。
PRAGMA user_version = 4;

-- 1. 科目 ---------------------------------------------------------------
CREATE TABLE account (
    code       INTEGER NOT NULL PRIMARY KEY,           -- 機械的に振る番号。画面には出さない
    input_key  TEXT    UNIQUE                          -- 入力キー（記帳で打つ短い文字）。任意
               CHECK (input_key = lower(trim(input_key)) AND input_key <> ''),
    name       TEXT    NOT NULL,
    category   TEXT    NOT NULL CHECK (category IN
               ('expense', 'income', 'asset', 'liability', 'carryover')),
                                                       -- 費用／収益／資産／負債／繰越
    sort_order INTEGER NOT NULL,
    is_active  INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
) STRICT;

-- 2. 月次 ---------------------------------------------------------------
CREATE TABLE month (
    yymm TEXT NOT NULL PRIMARY KEY                     -- 例 '2604'
         CHECK (yymm GLOB '[0-9][0-9][0-9][0-9]'
                AND substr(yymm, 3, 2) BETWEEN '01' AND '12')
) STRICT;

-- 5. 給与明細（伝票から参照するため先に作る）------------------------------
-- 項目のマスタ。会社によって項目が違うので、画面から追加できる。
CREATE TABLE payslip_item (
    id         INTEGER PRIMARY KEY,
    section    TEXT    NOT NULL CHECK (section IN
               ('taxable', 'nontaxable', 'deduction', 'tax', 'reference')),
                                                       -- 課税支給／非課税支給／控除／税金等／参考（計に含めない）
    name       TEXT    NOT NULL CHECK (name = trim(name) AND name <> ''),
    sign       INTEGER NOT NULL DEFAULT 1 CHECK (sign IN (1, -1)),
                                                       -- 区分の合計に足すなら 1、引くなら -1
    sort_order INTEGER NOT NULL,                       -- 区分の中での表示順
    is_active  INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    UNIQUE (section, name)
) STRICT;

CREATE TABLE payslip (
    id       INTEGER PRIMARY KEY,
    yymm     TEXT NOT NULL REFERENCES month (yymm),
    kind     TEXT NOT NULL CHECK (kind IN ('salary', 'bonus')),  -- 給与／賞与
    pay_date TEXT NOT NULL CHECK (date(pay_date) IS pay_date),   -- 仕訳の日付になる
    UNIQUE (yymm, kind)
) STRICT;

-- 項目ごとの金額。0 円の項目は行を作らない。
-- 引く項目もプラスで入れ、合計で引く。通常と逆向きのときだけマイナスで入れる。
CREATE TABLE payslip_amount (
    payslip_id INTEGER NOT NULL REFERENCES payslip (id) ON DELETE CASCADE,
    item_id    INTEGER NOT NULL REFERENCES payslip_item (id),
    amount     INTEGER NOT NULL CHECK (amount <> 0),
    PRIMARY KEY (payslip_id, item_id)
) STRICT;
CREATE INDEX idx_amount_item ON payslip_amount (item_id);

-- 使っている項目の区分や足し引きを変えると、過去の手取りが伝票と食い違う。
CREATE TRIGGER trg_item_update BEFORE UPDATE OF section, sign ON payslip_item
WHEN (NEW.section <> OLD.section OR NEW.sign <> OLD.sign)
     AND EXISTS (SELECT 1 FROM payslip_amount WHERE item_id = OLD.id)
BEGIN
    SELECT RAISE(ABORT, '使っている項目の区分と足し引きは変更できません');
END;

-- 明細ごとの合計。保存せず、読むたびに DB が計算する。
CREATE VIEW v_payslip AS
SELECT t.*,
       taxable_total + nontaxable_total AS gross_total,           -- 当月支給計
       taxable_total + nontaxable_total
           - deduction_total - tax_total AS net_pay               -- 手取り
FROM (
    SELECT p.id, p.yymm, p.kind, p.pay_date,
           coalesce(sum(i.sign * a.amount) FILTER (WHERE i.section = 'taxable'), 0)
               AS taxable_total,
           coalesce(sum(i.sign * a.amount) FILTER (WHERE i.section = 'nontaxable'), 0)
               AS nontaxable_total,
           coalesce(sum(i.sign * a.amount) FILTER (WHERE i.section = 'deduction'), 0)
               AS deduction_total,
           coalesce(sum(i.sign * a.amount) FILTER (WHERE i.section = 'tax'), 0)
               AS tax_total
    FROM payslip p
    LEFT JOIN payslip_amount a ON a.payslip_id = p.id
    LEFT JOIN payslip_item i ON i.id = a.item_id
    GROUP BY p.id
) t;

-- 3. 伝票と明細 -----------------------------------------------------------
CREATE TABLE slip (
    id         INTEGER PRIMARY KEY,
    yymm       TEXT NOT NULL REFERENCES month (yymm),  -- 所属月（日付とは独立）
    slip_date  TEXT NOT NULL CHECK (date(slip_date) IS slip_date), -- 'YYYY-MM-DD'
    status     TEXT NOT NULL DEFAULT 'draft'
               CHECK (status IN ('draft', 'confirmed')),           -- 仮／確定
    kind       TEXT NOT NULL DEFAULT 'normal'
               CHECK (kind IN ('normal', 'opening')),              -- 通常／開始残高
    payslip_id INTEGER UNIQUE REFERENCES payslip (id)  -- 給与明細から作った伝票だけ
) STRICT;
CREATE INDEX idx_slip_yymm ON slip (yymm, slip_date);
CREATE UNIQUE INDEX idx_slip_one_opening ON slip (kind) WHERE kind = 'opening';

CREATE TABLE slip_line (
    id            INTEGER PRIMARY KEY,
    slip_id       INTEGER NOT NULL REFERENCES slip (id) ON DELETE CASCADE,
    line_no       INTEGER NOT NULL,
    debit_code    INTEGER REFERENCES account (code),   -- B 借方コード
    debit_note    TEXT    NOT NULL DEFAULT '',         -- C 借方摘要
    debit_amount  INTEGER CHECK (debit_amount >= 0),   -- D 借方金額（NULL は未入力）
    credit_amount INTEGER CHECK (credit_amount >= 0),  -- E 貸方金額（NULL は未入力）
    credit_note   TEXT    NOT NULL DEFAULT '',         -- F 貸方摘要
    credit_code   INTEGER REFERENCES account (code),   -- G 貸方コード
    UNIQUE (slip_id, line_no)
) STRICT;
CREATE INDEX idx_line_debit  ON slip_line (debit_code);
CREATE INDEX idx_line_credit ON slip_line (credit_code);

-- 貸借一致を DB で守るトリガー。
-- 伝票は「仮で作る → 明細を入れる → 確定する」の順に登録する。
-- 確定後に直すときは、1 つのトランザクションの中で仮に戻し、直して再び確定する。
CREATE TRIGGER trg_slip_insert BEFORE INSERT ON slip
WHEN NEW.status = 'confirmed'
BEGIN
    SELECT RAISE(ABORT, '伝票は仮で作成してから確定してください');
END;

CREATE TRIGGER trg_slip_confirm BEFORE UPDATE OF status ON slip
WHEN NEW.status = 'confirmed'
BEGIN
    SELECT RAISE(ABORT, '明細がない伝票は確定できません')
    WHERE NOT EXISTS (SELECT 1 FROM slip_line WHERE slip_id = NEW.id);
    SELECT RAISE(ABORT, 'コードも金額もない明細があります')
    WHERE EXISTS (
        SELECT 1 FROM slip_line
        WHERE slip_id = NEW.id
          AND debit_code  IS NULL AND debit_amount  IS NULL
          AND credit_code IS NULL AND credit_amount IS NULL);
    SELECT RAISE(ABORT, 'コードと金額の片方だけが入力された明細があります')
    WHERE EXISTS (
        SELECT 1 FROM slip_line
        WHERE slip_id = NEW.id
          AND ((debit_code  IS NULL) <> (debit_amount  IS NULL)
            OR (credit_code IS NULL) <> (credit_amount IS NULL)));
    SELECT RAISE(ABORT, '繰越の科目は開始残高の伝票でしか使えません')
    WHERE NEW.kind = 'normal' AND EXISTS (
        SELECT 1 FROM slip_line l
        JOIN account a ON a.code IN (l.debit_code, l.credit_code)
        WHERE l.slip_id = NEW.id AND a.category = 'carryover');
    SELECT RAISE(ABORT, '借方合計と貸方合計が一致しません')
    WHERE (SELECT coalesce(sum(debit_amount), 0) <> coalesce(sum(credit_amount), 0)
           FROM slip_line WHERE slip_id = NEW.id);
END;

CREATE TRIGGER trg_line_insert BEFORE INSERT ON slip_line
WHEN (SELECT status FROM slip WHERE id = NEW.slip_id) = 'confirmed'
BEGIN
    SELECT RAISE(ABORT, '確定済みの伝票の明細は変更できません');
END;

CREATE TRIGGER trg_line_update BEFORE UPDATE ON slip_line
WHEN EXISTS (SELECT 1 FROM slip
             WHERE id IN (OLD.slip_id, NEW.slip_id) AND status = 'confirmed')
BEGIN
    SELECT RAISE(ABORT, '確定済みの伝票の明細は変更できません');
END;

CREATE TRIGGER trg_line_delete BEFORE DELETE ON slip_line
WHEN (SELECT status FROM slip WHERE id = OLD.slip_id) = 'confirmed'
BEGIN
    SELECT RAISE(ABORT, '確定済みの伝票の明細は変更できません');
END;

-- 集計の入口。1 行に並んだ借方と貸方を「1 行 1 科目」に開く。
-- 仮の伝票はここで除くので、集計側で除外を忘れることがない。
CREATE VIEW v_posting AS
SELECT s.yymm, s.slip_date, s.kind, s.id AS slip_id,
       l.debit_code AS code, l.debit_amount AS debit, 0 AS credit,
       l.id AS line_id, l.debit_note, l.credit_note
FROM slip s JOIN slip_line l ON l.slip_id = s.id
WHERE s.status = 'confirmed' AND l.debit_code IS NOT NULL
UNION ALL
SELECT s.yymm, s.slip_date, s.kind, s.id,
       l.credit_code, 0, l.credit_amount,
       l.id, l.debit_note, l.credit_note
FROM slip s JOIN slip_line l ON l.slip_id = s.id
WHERE s.status = 'confirmed' AND l.credit_code IS NOT NULL;

-- 4. 定型仕訳（1 件が 1 行の伝票になる）-----------------------------------
CREATE TABLE recurring_entry (
    id          INTEGER PRIMARY KEY,
    debit_code  INTEGER NOT NULL REFERENCES account (code),
    debit_note  TEXT    NOT NULL DEFAULT '',
    amount      INTEGER CHECK (amount >= 0),           -- NULL なら仮の伝票を作る
    credit_note TEXT    NOT NULL DEFAULT '',
    credit_code INTEGER NOT NULL REFERENCES account (code),
    sort_order  INTEGER NOT NULL DEFAULT 0,
    is_active   INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
) STRICT;

-- 6. サブスク ------------------------------------------------------------
CREATE TABLE subscription (
    id           INTEGER PRIMARY KEY,
    service      TEXT    NOT NULL,
    status       TEXT    NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active', 'cancelling', 'ended')),
                                                       -- 契約中／解約予定／終了
    genre        TEXT    NOT NULL DEFAULT '',          -- 分類
    cycle_months INTEGER NOT NULL CHECK (cycle_months > 0),
    amount       INTEGER NOT NULL CHECK (amount >= 0),
    last_paid_on TEXT    CHECK (last_paid_on IS NULL OR date(last_paid_on) IS last_paid_on),
    billing_day  INTEGER CHECK (billing_day BETWEEN 1 AND 31),
                                                       -- 本来の支払日。NULL なら直近の支払日の日
    card_code    INTEGER REFERENCES account (code),    -- 支払カード
    note         TEXT    NOT NULL DEFAULT '',
    renewal_unknown INTEGER NOT NULL DEFAULT 0 CHECK (renewal_unknown IN (0, 1))
                                                       -- 1 なら次回更新日は要確認。計算しない
) STRICT;

-- 7. 通勤経路 ------------------------------------------------------------
CREATE TABLE commute_route (
    id         INTEGER PRIMARY KEY,
    name       TEXT    NOT NULL UNIQUE,                -- 行き・帰りの駅の組
    ic_fare    INTEGER NOT NULL DEFAULT 0 CHECK (ic_fare >= 0),
    card_fare  INTEGER NOT NULL DEFAULT 0 CHECK (card_fare >= 0),
    ic_code    INTEGER NOT NULL REFERENCES account (code),  -- IC の支払元
    card_code  INTEGER NOT NULL REFERENCES account (code),  -- カードの支払元
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_active  INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
) STRICT;
