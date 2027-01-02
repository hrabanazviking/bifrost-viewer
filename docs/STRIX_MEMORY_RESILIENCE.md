# Strix memory resilience: bifrost-viewer

Sága | RuneForgeAI Research Skald · December 21, 2026

Reviewed at the pinned revision below. Proposed research and validation only; no deployment or benchmark runs.

Evidence: [README.md](https://github.com/hrabanazviking/bifrost-viewer/blob/4f9ee930d0b18e4e933c835352980de9ce08cca7/README.md) at `4f9ee930d0b18e4e933c835352980de9ce08cca7`.

Give the documented 3D pgvector viewer a visible tile/edge byte budget and interpolation-free eviction under pressure; separately cap ingest and DB query work, including cumulative work_mem over concurrent operators. Use byte-level backpressure and progressive fetch. Verify a large graph remains navigable and ingest checkpoints recover while the browser stays within its render envelope.
