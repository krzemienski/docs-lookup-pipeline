"""CLI for Docs Lookup Pipeline."""

from __future__ import annotations

import argparse
import json

from .core import DocLookupPipeline, DocCache, detect_stale_patterns


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="docs-lookup",
        description="Documentation lookup, caching, and freshness pipeline",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # lookup
    lp = subparsers.add_parser("lookup", help="Look up documentation for a library")
    lp.add_argument("library", help="Library name (e.g., next, react, supabase)")
    lp.add_argument("topic", help="Topic to look up (e.g., app-router, hooks, auth)")
    lp.add_argument("--version", help="Specific version to look up")
    lp.add_argument("--cache-dir", help="Cache directory")
    lp.add_argument("--format", choices=["text", "json"], default="text")

    # check
    cp = subparsers.add_parser("check", help="Check code for stale API patterns")
    cp.add_argument("file", help="Source file to check")
    cp.add_argument("library", help="Library name to check against")

    # stats
    sp = subparsers.add_parser("stats", help="Show pipeline cache statistics")
    sp.add_argument("--cache-dir", help="Cache directory")

    args = parser.parse_args()

    if args.command == "lookup":
        cache = DocCache(cache_dir=args.cache_dir) if args.cache_dir else DocCache()
        pipeline = DocLookupPipeline(cache=cache)
        result = pipeline.lookup(args.library, args.topic, version=args.version)

        if args.format == "json":
            print(json.dumps(result.to_dict(), indent=2))
        else:
            if result.found:
                entry = result.best_entry
                print(f"Found: {entry.library} — {entry.topic}")
                print(f"Source: {entry.source.value}")
                print(f"Freshness: {entry.freshness.value}")
                print(f"URL: {entry.url}")
                print(f"\n{entry.content}")
            else:
                print(f"No documentation found for {args.library} {args.topic}")
                print(f"Sources tried: {', '.join(s.value for s in result.sources_tried)}")

    elif args.command == "check":
        from pathlib import Path
        code = Path(args.file).read_text(encoding="utf-8")
        findings = detect_stale_patterns(code, args.library)
        if findings:
            print(f"Found {len(findings)} potentially stale pattern(s):")
            for f in findings:
                print(f"  Line {f['line']}: {f['snippet']}")
                print(f"    Recommendation: {f['recommendation']}")
        else:
            print(f"No stale patterns detected for {args.library}")

    elif args.command == "stats":
        cache = DocCache(cache_dir=args.cache_dir) if args.cache_dir else DocCache()
        pipeline = DocLookupPipeline(cache=cache)
        stats = pipeline.get_stats()
        print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
