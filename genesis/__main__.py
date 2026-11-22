"""CLI: python -m genesis <command> ...

There is no authentication yet: `--as` names the acting principal and every
command is checked against that principal's workspace role.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from psycopg import sql

from . import acl, answer, answer_eval, memory_eval, db, deletion, demo, embeddings, evaluate, importer, search

REPO = Path(__file__).resolve().parent.parent


def _ids(conn, handle: str, ws_slug: str | None = None):
    p = acl.principal_id(conn, handle)
    return (p, acl.workspace_id(conn, ws_slug)) if ws_slug else (p, None)


def _embedder_or_none(required: bool = False):
    if embeddings.model_available():
        return embeddings.default_embedder()
    msg = f"embedding model {embeddings.E5_MODEL} not downloaded (run: python -m genesis download-model)"
    if required:
        raise SystemExit("error: " + msg)
    print("note: " + msg + " — vector steps skipped", file=sys.stderr)
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="genesis")
    ap.add_argument("--schema", help="PostgreSQL schema (default: $GENESIS_SCHEMA or 'genesis')")
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("migrate", help="apply migrations")
    m.add_argument("--down", action="store_true", help="roll back all migrations")

    sub.add_parser("download-model", help=f"one-time download of {embeddings.E5_MODEL} (~1.1 GB)")

    sub.add_parser("seed-demo", help="create alice/bob/carol, two workspaces, import + embed fixtures")

    i = sub.add_parser("import", help="import explicitly chosen .md/.txt files or directories")
    i.add_argument("--as", dest="who", required=True)
    i.add_argument("--workspace", required=True)
    i.add_argument("--no-embed", action="store_true", help="skip embedding the new chunks")
    i.add_argument("paths", nargs="+", type=Path)

    sub.add_parser("embed", help="embed every current chunk that has no embedding yet")

    s = sub.add_parser("search", help="search inside one workspace")
    s.add_argument("--as", dest="who", required=True)
    s.add_argument("--workspace", required=True)
    s.add_argument("--strategy", choices=sorted(search.STRATEGIES), default="hybrid")
    s.add_argument("--min-similarity", type=float, default=None)
    s.add_argument("-k", type=int, default=5)
    s.add_argument("query")

    a = sub.add_parser("answer", help="grounded answer with citations, or an explicit abstain")
    a.add_argument("--as", dest="who", required=True)
    a.add_argument("--workspace", required=True)
    a.add_argument("--json", action="store_true", help="print the plan §5 answer schema")
    a.add_argument("question")

    d = sub.add_parser("delete", help="request deletion of a document (soft delete + job)")
    d.add_argument("--as", dest="who", required=True)
    d.add_argument("document_id")

    sub.add_parser("process-deletions", help="run pending deletion jobs")

    e = sub.add_parser("eval", help="compare lexical / vector / hybrid in a fresh schema")
    e.add_argument("--dataset", type=Path, default=evaluate.DEFAULT_DATASET)
    e.add_argument("--eval-schema", default="genesis_eval",
                   help="schema rebuilt from scratch for a reproducible run")
    e.add_argument("--lexical-only", action="store_true")
    e.add_argument("--out", type=Path, default=REPO / "reports")

    args = ap.parse_args(argv)

    if args.cmd == "download-model":
        print(embeddings.download_model())
        return 0

    if args.cmd == "eval":
        emb = None if args.lexical_only else _embedder_or_none(required=True)
        conn = db.connect(args.eval_schema)
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(args.eval_schema)))
        conn.commit()
        conn.close()
        conn = db.connect(args.eval_schema)
        db.migrate(conn)
        demo.seed(conn, embedder=emb)
        report = evaluate.compare(conn, emb, args.dataset)
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "retrieval-comparison.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        md = evaluate.to_markdown(report)
        (args.out / "retrieval-comparison.md").write_text(md, encoding="utf-8")
        print(md)
        arep = answer_eval.compare(conn, emb, args.dataset)
        (args.out / "answer-eval.json").write_text(
            json.dumps(arep, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        amd = answer_eval.to_markdown(arep)
        (args.out / "answer-eval.md").write_text(amd, encoding="utf-8")
        print(amd.split("## Per-query outcome")[0])
        mrep = memory_eval.run(conn)
        (args.out / "memory-eval.md").write_text(memory_eval.to_markdown(mrep), encoding="utf-8")
        print(f"memory eval: {mrep['passed']}/{mrep['n']} passed, violations {mrep['violations']}")
        return 0

    conn = db.connect(args.schema)
    if args.cmd == "migrate":
        done = db.migrate(conn, "down" if args.down else "up")
        print(("rolled back: " if args.down else "applied: ") + (", ".join(done) or "nothing"))
    elif args.cmd == "seed-demo":
        db.migrate(conn)
        ids = demo.seed(conn, embedder=_embedder_or_none())
        print(json.dumps(ids, indent=2))
    elif args.cmd == "import":
        p, ws = _ids(conn, args.who, args.workspace)
        for path in args.paths:
            results = (importer.import_tree(conn, p, ws, path) if path.is_dir()
                       else [importer.import_file(conn, p, ws, path)])
            for r in results:
                print(f"{r.action:12} v{r.version_no or '-'} chunks={r.chunk_count} {r.canonical_uri}"
                      + (f"  ({r.detail})" if r.detail else ""))
        if not args.no_embed and (emb := _embedder_or_none()):
            print(f"embedded {embeddings.embed_pending(conn, emb, ws)} chunks")
    elif args.cmd == "embed":
        emb = _embedder_or_none(required=True)
        print(f"embedded {embeddings.embed_pending(conn, emb)} chunks")
    elif args.cmd == "search":
        p, ws = _ids(conn, args.who, args.workspace)
        emb = None if args.strategy == "lexical" else _embedder_or_none(required=True)
        res = search.search(conn, p, ws, args.query, top_k=args.k, strategy=args.strategy,
                            embedder=emb, min_similarity=args.min_similarity)
        print(f"status={res.status} strategy={res.strategy} hits={len(res.hits)} "
              f"latency={res.latency_ms:.1f}ms run={res.run_id}")
        for n, h in enumerate(res.hits, 1):
            snippet = " ".join(h.text.split())[:120]
            ranks = f"lex#{h.lexical_rank or '-'} vec#{h.vector_rank or '-'}"
            print(f"{n}. [{h.score:.3f} {ranks}] {h.title} — {h.canonical_uri}#chunk{h.ordinal}"
                  f" ({h.char_start}-{h.char_end})\n   {snippet}")
    elif args.cmd == "answer":
        p, ws = _ids(conn, args.who, args.workspace)
        res = answer.answer(conn, p, ws, args.question, embedder=_embedder_or_none())
        if args.json:
            print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
        elif res.status == "answered":
            print(res.answer)
            for i, c in enumerate(res.citations, 1):
                print(f"  [{i}] {c.canonical_uri} chars {c.start}-{c.end} (version {c.document_version[:8]})")
        else:
            print(f"abstained: {res.abstain_reason}")
        for lim in res.limitations:
            print(f"  note: {lim}")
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
