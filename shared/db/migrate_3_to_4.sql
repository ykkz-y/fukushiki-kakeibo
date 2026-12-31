-- 版 3 の DB を版 4 にする。トランザクションの中で実行する。
-- サブスクに「次回更新日は要確認」の印を加えるだけで、今あるデータは変わらない。
ALTER TABLE subscription ADD COLUMN
    renewal_unknown INTEGER NOT NULL DEFAULT 0 CHECK (renewal_unknown IN (0, 1));
PRAGMA user_version = 4;
