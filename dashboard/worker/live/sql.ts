// The small SQL surface the live hub needs. The hub logic (core.ts) is written
// against it so it runs both inside the Durable Object (ctx.storage.sql, SQLite in
// workerd) and in Node's test runner (node:sqlite) without workerd.

export type SqlValue = string | number | null;
export type Row = Record<string, SqlValue>;

export interface SqlStore {
  /** Run one statement with `?` bindings; the result rows (empty for writes). */
  all(query: string, ...params: SqlValue[]): Row[];
  /** Run `fn` atomically: all of its writes, or none when it throws. Not nestable. */
  transaction<T>(fn: () => T): T;
}

/** ctx.storage of a SQLite-backed Durable Object. */
export function durableObjectSql(storage: DurableObjectStorage): SqlStore {
  return {
    // Rows are consumed at once (toArray): a cursor held across an await has no
    // snapshot isolation, and the hub never awaits in the middle of its work.
    all: (query, ...params) => storage.sql.exec(query, ...params).toArray() as Row[],
    transaction: (fn) => storage.transactionSync(fn),
  };
}

/** Anything shaped like node:sqlite's DatabaseSync (used by the tests). */
export interface SyncDatabase {
  prepare(query: string): { all(...params: SqlValue[]): unknown[] };
  exec(query: string): void;
}

export function syncDatabaseSql(db: SyncDatabase): SqlStore {
  return {
    all: (query, ...params) => db.prepare(query).all(...params) as Row[],
    transaction: (fn) => {
      db.exec("BEGIN");
      try {
        const out = fn();
        db.exec("COMMIT");
        return out;
      } catch (e) {
        db.exec("ROLLBACK");
        throw e;
      }
    },
  };
}
