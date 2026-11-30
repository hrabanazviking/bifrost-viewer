# Dependency & license review — S-020 (all repos)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §19 S-020, §20.2)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Method:** verified from disk — each repo's `pyproject.toml`, its `uv.lock`
(exact pins), and the installed distributions' metadata in its `.venv`
(`License-Expression`, license classifiers, and bundled LICENSE files where
metadata was imprecise). No package appears here that is not in a lockfile
or an installed venv. Installed versions below are the versions the
S-020 full regression actually ran against.

All three repos are themselves **MIT** (`LICENSE` in each repo root,
Copyright Volmarr Wyrd). Nothing in the dependency set is GPL; the only
copyleft present is LGPL-3.0 (psycopg family, used as a dynamically
linked library) and file-level MPL-2.0 (certifi, orjson, tqdm) — both
compatible with public release of this MIT codebase, with the usual
obligations: keep the psycopg LGPL license text with binary
distributions, and MPL-covered files keep their license on
redistribution. No dependency requires source disclosure of Bifröst
itself.

## Declared dependencies (pyproject.toml) and pinning

Every repo declares lower bounds (`>=`) in `pyproject.toml` and pins
**exact** versions in `uv.lock` — installs must go through the lockfile
(`uv sync`) for reproducibility. The local venvs on purplelongship match
the lockfiles.

### ingest-viewer (bifrost-viewer) 0.2.0 — requires-python >=3.13

Declared: fastapi, uvicorn[standard], psycopg[binary], psycopg-pool,
pgvector, numpy, umap-learn, hdbscan, scikit-learn, networkx, httpx,
orjson, python-dotenv, typer, rich, skein-kg (path `../skein-kg`),
skry-kg (path `../skry-kg`); dev: pytest.

Installed set actually exercised by the regression (51 distributions):

| Package | Version | License |
|---|---|---|
| annotated-doc | 0.0.4 | MIT |
| annotated-types | 0.7.0 | MIT |
| anyio | 4.13.0 | MIT |
| certifi | 2026.4.22 | MPL-2.0 |
| click | 8.4.0 | BSD-3-Clause |
| fastapi | 0.136.1 | MIT |
| h11 | 0.16.0 | MIT |
| hdbscan | 0.8.43 | BSD (bundled LICENSE text; metadata declares only "OSI Approved") |
| httpcore | 1.0.9 | BSD-3-Clause |
| httptools | 0.7.1 | MIT |
| httpx | 0.28.1 | BSD-3-Clause |
| idna | 3.15 | BSD-3-Clause |
| iniconfig | 2.3.0 | MIT |
| joblib | 1.5.3 | BSD-3-Clause |
| llvmlite | 0.47.0 | BSD-2-Clause AND Apache-2.0 WITH LLVM-exception |
| markdown-it-py | 4.2.0 | MIT |
| mdurl | 0.1.2 | MIT |
| networkx | 3.6.1 | BSD-3-Clause |
| numba | 0.65.1 | BSD (bundled LICENSE text) |
| numpy | 2.4.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| orjson | 3.11.9 | MPL-2.0 AND (Apache-2.0 OR MIT) |
| packaging | 26.2 | Apache-2.0 OR BSD-2-Clause |
| pgvector | 0.4.2 | MIT |
| pluggy | 1.6.0 | MIT |
| psycopg | 3.3.4 | LGPL-3.0-only |
| psycopg-binary | 3.3.4 | LGPL-3.0-only |
| psycopg-pool | 3.3.1 | LGPL-3.0-only |
| pydantic | 2.13.4 | MIT |
| pydantic_core | 2.46.4 | MIT |
| Pygments | 2.20.0 | BSD-2-Clause |
| pynndescent | 0.6.0 | BSD-2-Clause |
| pytest | 9.0.3 | MIT (dev) |
| python-dotenv | 1.2.2 | BSD-3-Clause |
| PyYAML | 6.0.3 | MIT |
| rich | 15.0.0 | MIT |
| scikit-learn | 1.8.0 | BSD-3-Clause |
| scipy | 1.17.1 | BSD-3-Clause (bundled LICENSE.txt; bundles OpenBLAS/LAPACK, BSD) |
| shellingham | 1.5.4 | ISC |
| skein-kg | 0.1.1 | MIT (sibling repo, path dependency) |
| skry-kg | 0.1.0 | MIT (sibling repo, path dependency) |
| starlette | 1.0.0 | BSD-3-Clause |
| threadpoolctl | 3.6.0 | BSD |
| tqdm | 4.67.3 | MPL-2.0 AND MIT |
| typer | 0.25.1 | MIT |
| typing-inspection | 0.4.2 | MIT |
| typing_extensions | 4.15.0 | PSF-2.0 |
| umap-learn | 0.5.12 | BSD-3-Clause (project license; metadata declares only "OSI Approved") |
| uvicorn | 0.47.0 | BSD-3-Clause |
| uvloop | 0.22.1 | Apache-2.0 (metadata: "Apache Software License") |
| watchfiles | 1.2.0 | MIT |
| websockets | 16.0 | BSD-3-Clause |

### skein-kg 0.1.1 — requires-python >=3.13

Declared: numpy, psycopg[binary], pgvector, httpx, python-dotenv, typer,
rich; dev: pytest. Installed set (24 distributions) is the shared subset
of the table above at identical versions (annotated-doc 0.0.4, anyio
4.13.0, certifi 2026.4.22 MPL-2.0, click 8.4.0, h11 0.16.0, httpcore
1.0.9, httpx 0.28.1, idna 3.15, iniconfig 2.3.0, markdown-it-py 4.2.0,
mdurl 0.1.2, numpy 2.4.5, packaging 26.2, pgvector 0.4.2, pluggy 1.6.0,
psycopg 3.3.4 LGPL-3.0-only, psycopg-binary 3.3.4 LGPL-3.0-only,
Pygments 2.20.0, pytest 9.0.3, python-dotenv 1.2.2, rich 15.0.0,
shellingham 1.5.4, typer 0.25.1). Build backend: hatchling (declared in
`[build-system]`, not a runtime dependency).

### skry-kg 0.1.0 — requires-python >=3.13

Declared and installed: identical dependency set and versions to
skein-kg (24 distributions; same table). Build backend: hatchling.

## Flags (roadmap §20.2)

1. **Undeclared optional imports (pre-existing).** Two non-canonical
   code paths import packages that are declared in no `pyproject.toml`
   and are not installed: `ingest/ingest.py` imports `unstructured`
   (line 171) and `clients/` imports `mcp`. Their suites
   (`ingest/tests/`, `clients/tests/`) are outside the canonical
   `tests/` gate and fail on import — recorded with evidence in
   `S020_CLOSING.md`. Before any public release that advertises those
   paths, either declare + pin the packages or remove the paths.
2. **Imprecise license metadata.** hdbscan and umap-learn declare only
   "OSI Approved" in distribution metadata; their bundled/project
   license texts are BSD-family. Recorded above from the bundled
   LICENSE files; no action needed beyond this note.
3. **LGPL-3.0 (psycopg, psycopg-binary, psycopg-pool).** Compatible
   with MIT release as a dynamically linked library; binary
   redistributions must carry the LGPL text and allow relinking.
4. **MPL-2.0 (certifi, orjson dual-licensed, tqdm dual-licensed).**
   File-level copyleft only; no effect on Bifröst's own files.
5. **Lower-bound-only declarations.** `pyproject.toml` uses `>=`
   ranges; the committed `uv.lock` in each repo is the pin of record.
   CI syncs from the lockfile.
6. **Sibling path dependencies.** ingest-viewer depends on skein-kg /
   skry-kg by relative path (`../skein-kg`, `../skry-kg`). A standalone
   public clone of bifrost-viewer alone will not sync; the migration
   guide and the CI workflow both check out all three repos side by
   side. Per §20.3, the long-term road is versioned releases of
   Skein/Skry consumed as pinned packages.
7. **System (non-Python) dependencies**, from the phase records:
   PostgreSQL 18.6 with pgvector (knowledge DB), Ollama (local models,
   `VIEWER_OLLAMA_URL`), LibreOffice 26.2.7.3 (S-013 conversions,
   system install, LGPL/MPL — invoked as a subprocess, not linked).

## Verdict

No unknown-license and no GPL dependency is in the installed sets; no
license blocks public release of the three MIT repos. The release-time
obligations are items 3–4, and the honesty items are 1, 2, 5 and 6.
