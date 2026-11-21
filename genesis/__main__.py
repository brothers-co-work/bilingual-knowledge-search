"""CLI: python -m genesis <command> ...

There is no authentication in v0.1: `--as` names the acting principal and every
command is checked against that principal's workspace role.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from psycopg import sql

from . import acl, db, deletion, demo, evaluate, importer, search

REPO = Path(__file__).resolve().parent.parent


def _ids(conn, handle: str, ws_slug: str | None = None):
    p = acl.principal_id(conn, handle)
    return (p, acl.workspace_id(conn, ws_slug)) if ws_slug else (p, None)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="genesis")
    ap.add_argument("--schema", help="PostgreSQL schema (default: $GENESIS_SCHEMA or 'genesis')")
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("migrate", help="apply migrations")
    m.add_argument("--down", action="store_true", help="roll back all migrations")

    sub.add_parser("seed-demo", help="create alice/bob/carol, two workspaces, import fixtures")

    i = sub.add_parser("import", help="import explicitly chosen .md/.txt files or directories")
    i.add_argument("--as", dest="who", required=True)
    i.add_argument("--workspace", required=True)
    i.add_argument("paths", nargs="+", type=Path)

    s = sub.add_parser("search", help="lexical search inside one workspace")
    s.add_argument("--as", dest="who", required=True)
    s.add_argument("--workspace", required=True)
    s.add_argument("-k", type=int, default=5)
    s.add_argument("query")

    d = sub.add_parser("delete", help="request deletion of a document (soft delete + job)")
    d.add_argument("--as", dest="who", required=True)
    d.add_argument("document_id")

    sub.add_parser("process-deletions", help="run pending deletion jobs")

    e = sub.add_parser("eval", help="run the retrieval evaluation in a fresh schema")
    e.add_argument("--dataset", type=Path, default=evaluate.DEFAULT_DATASET)
    e.add_argument("--eval-schema", default="genesis_eval",
                   help="schema rebuilt from scratch for a reproducible run")
    e.add_argument("--out", type=Path, default=REPO / "reports")

    args = ap.parse_args(argv)

    if args.cmd == "eval":
        conn = db.connect(args.eval_schema)
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(args.eval_schema)))
        conn.commit()
        conn.close()
        conn = db.connect(args.eval_schema)
        db.migrate(conn)
        demo.seed(conn)
        report = evaluate.run(conn, args.dataset)
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "baseline-lexical.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        md = evaluate.to_markdown(report)
        (args.out / "baseline-lexical.md").write_text(md, encoding="utf-8")
        print(md)
        return 0

    conn = db.connect(args.schema)
    if args.cmd == "migrate":
        done = db.migrate(conn, "down" if args.down else "up")
        print(("rolled back: " if args.down else "applied: ") + (", ".join(done) or "nothing"))
    elif args.cmd == "seed-demo":
        db.migrate(conn)
        ids = demo.seed(conn)
        print(json.dumps(ids, indent=2))
    elif args.cmd == "import":
        p, ws = _ids(conn, args.who, args.workspace)
        for path in args.paths:
            results = (importer.import_tree(conn, p, ws, path) if path.is_dir()
                       else [importer.import_file(conn, p, ws, path)])
            for r in results:
                print(f"{r.action:12} v{r.version_no or '-'} chunks={r.chunk_count} {r.canonical_uri}"
                      + (f"  ({r.detail})" if r.detail else ""))
    elif args.cmd == "search":
        p, ws = _ids(conn, args.who, args.workspace)
        res = search.search(conn, p, ws, args.query, top_k=args.k)
        print(f"status={res.status} hits={len(res.hits)} latency={res.latency_ms:.1f}ms")
        for n, h in enumerate(res.hits, 1):
            snippet = " ".join(h.text.split())[:120]
            print(f"{n}. [{h.score:.3f}] {h.title} — {h.canonical_uri}#chunk{h.ordinal}"
                  f" ({h.char_start}-{h.char_end})\n   {snippet}")
    elif args.cmd == "delete":
        p, _ = _ids(conn, args.who)
        print("deletion job:", deletion.request_document_deletion(conn, p, args.document_id))
    elif args.cmd == "process-deletions":
        print(json.dumps(deletion.process_deletion_jobs(conn), indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (acl.AccessDenied, acl.NotFound, importer.ImportRejected) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
