"""Basic usage of the Docs Lookup Pipeline."""

from docs_lookup_pipeline.core import DocLookupPipeline, DocCache, detect_stale_patterns

# Create pipeline with cache
cache = DocCache(max_entries=100)
pipeline = DocLookupPipeline(cache=cache)

# Look up documentation
print("=== Documentation Lookups ===")
result1 = pipeline.lookup("next", "app-router")
print(f"Next.js App Router: {result1.status.value}")
if result1.best_entry:
    print(f"  Source: {result1.best_entry.source.value}")
    print(f"  Freshness: {result1.best_entry.freshness.value}")
    print(f"  Content: {result1.best_entry.content[:100]}...")

result2 = pipeline.lookup("react", "hooks", version="18")
print(f"\nReact Hooks v18: {result2.status.value}")

# Second lookup should hit cache
result3 = pipeline.lookup("next", "app-router")
print(f"\nNext.js App Router (cached): {result3.status.value}")

# Batch lookup
print("\n=== Batch Lookup ===")
results = pipeline.batch_lookup([
    ("supabase", "auth"),
    ("tailwind", "dark-mode"),
    ("typescript", "generics"),
])
for r in results:
    print(f"  {r.library}/{r.query.split()[-1]}: {r.status.value}")

# Check for stale patterns
print("\n=== Stale Pattern Detection ===")
sample_code = """
import { getServerSideProps } from 'next'
import { useRouter } from 'next/router'
import Image from 'next/image'

export default function Page({ data }) {
    const router = useRouter()
    return <Image src="/photo.jpg" layout="fill" />
}

export async function getServerSideProps() {
    return { props: {} }
}
"""

findings = detect_stale_patterns(sample_code, "next")
print(f"Found {len(findings)} stale pattern(s):")
for f in findings:
    print(f"  Line {f['line']}: {f['pattern']}")
    print(f"    Fix: {f['recommendation']}")

# Pipeline stats
print(f"\n=== Pipeline Stats ===")
print(f"  Lookups: {pipeline.lookup_count}")
print(f"  Hit rate: {pipeline.hit_rate:.0%}")
print(f"  Cache size: {cache.size}")

# Full report
print(pipeline.format_report())
