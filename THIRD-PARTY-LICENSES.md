# Third-Party Licences

PIVOT is licensed under the Apache License 2.0 (see `LICENSE`). It bundles or
links against the third-party components listed below. This file is the
inventory referenced by the spec (§13.6). It is maintained by hand; keep it in
step with `server/requirements.txt` and `frontend/package.json`.

> **Checking:** `python -m pivot.tools.licenses` (run from `server/`) prints the
> licence of every installed Python package, and `--check` exits non-zero on a
> denied (GPL/AGPL strong-copyleft) runtime licence. CI runs the `--check` form
> on every pull request (§13.7) and prints an informational
> `npx license-checker --production --summary` for the frontend. Neither
> rewrites or validates this file.

## Licence policy

| Class | Licences | Linked into the distributed `.exe`? |
|-------|----------|-------------------------------------|
| Allowed (permissive) | MIT, BSD-2/3-Clause, Apache-2.0, ISC, Python-2.0 | Yes |
| Allowed (weak copyleft, dynamic link only) | LGPL-2.1 | Yes — dynamically linked, replaceable (see `REBUILD-LGPL.md`) |
| Allowed (weak copyleft, file level) | MPL-2.0 (tqdm) | Yes, unmodified |
| Allowed (build tool only) | GPL-2.0-with-linking-exception (PyInstaller) | No — build tool; exception permits permissive output |
| **Denied** | GPL-2.0, GPL-3.0, AGPL-3.0 (strong copyleft) | **Never** |

## Runtime dependency inventory

| Component | Version (pin) | Licence | Type | Obligation |
|-----------|---------------|---------|------|------------|
| faster-whisper | 1.x | MIT | Permissive | Attribution |
| CTranslate2 | 4.x | MIT | Permissive | Attribution |
| FastAPI | 0.11x | MIT | Permissive | Attribution |
| Starlette | 0.x | BSD-3-Clause | Permissive | Attribution |
| Uvicorn | 0.x | BSD-3-Clause | Permissive | Attribution |
| numpy | 2.x | BSD-3-Clause | Permissive | Attribution |
| scipy | 1.x | BSD-3-Clause | Permissive | Attribution |
| soundfile | 0.x | BSD-3-Clause | Permissive | Attribution |
| libsndfile (native, via soundfile) | 1.2.x | LGPL-2.1 | Weak copyleft | Dynamic link — replaceable |
| SQLAlchemy | 2.x | MIT | Permissive | Attribution |
| pydantic / pydantic-settings | 2.x | MIT | Permissive | Attribution |
| cryptography (Ed25519 update verification, self-signed TLS certificate) | ≥ 50 | Apache-2.0 / BSD-3-Clause | Permissive | Attribution |
| websockets | ≥ 12 | BSD-3-Clause | Permissive | Attribution |
| python-multipart | 0.0.x | Apache-2.0 | Permissive | Attribution |
| React / React DOM | 18.x | MIT | Permissive | Attribution |

> **No FFmpeg:** faster-whisper depends on PyAV, but the published PyAV wheels
> bundle FFmpeg linked against GPL-2.0+ libx264/libx265. The release build
> uninstalls PyAV and bundles a stub in its place (`packaging/stubs/av`); PIVOT
> passes audio to faster-whisper as numpy arrays, so PyAV is never called. The
> PyInstaller spec fails the build if any FFmpeg or x264/x265 library is bundled.
> aiortc (WebRTC) is not shipped either.

> **Updates are self-contained:** the in-app updater downloads a release archive,
> verifies its SHA-256 and its Ed25519 signature (via `cryptography`) against the
> public key embedded in the app, and stages it for the next restart — the same
> on Windows and Linux. No third-party update engine is bundled.

### Indirect runtime packages

These come in through the packages above (mostly faster-whisper and the web
stack) and are bundled too. All are permissive apart from tqdm.

| Component | Licence | Pulled in by |
|-----------|---------|--------------|
| huggingface-hub, hf-xet | Apache-2.0 | faster-whisper (model download) |
| tokenizers | Apache-2.0 | faster-whisper |
| onnxruntime | MIT (bundles third-party code; see its `ThirdPartyNotices.txt`) | faster-whisper (voice-activity filter) |
| tqdm | MPL-2.0 AND MIT | faster-whisper, huggingface-hub |
| fsspec, filelock | BSD-3-Clause / MIT | huggingface-hub |
| httpx2, httpcore2 | BSD-3-Clause | huggingface-hub, FastAPI |
| PyYAML, packaging | MIT / Apache-2.0 OR BSD-2-Clause | huggingface-hub, CTranslate2, onnxruntime |
| opentelemetry-api | Apache-2.0 | FastAPI |
| truststore | MIT | httpx2 |
| anyio, idna, h11, click | MIT / BSD-3-Clause | Starlette, Uvicorn, httpx2 |
| colorama | BSD-3-Clause | click (Windows only) |
| httptools, uvloop, watchfiles, python-dotenv | MIT / BSD-3-Clause | `uvicorn[standard]` (uvloop is Linux-only) |
| pydantic-core, annotated-types, annotated-doc, typing-inspection, typing-extensions | MIT / PSF-2.0 | pydantic, FastAPI |
| cffi, pycparser | MIT-0 / BSD-3-Clause | soundfile, cryptography |

> **tqdm (MPL-2.0):** MPL-2.0 is file-level weak copyleft. PIVOT ships tqdm
> unmodified; its licence text is in its `dist-info` folder, and its source is
> at <https://github.com/tqdm/tqdm>. If PIVOT ever modifies tqdm's files, those
> changes must be published under MPL-2.0.

## Build-tooling inventory (not linked into the distributed binary)

| Component | Licence | Note |
|-----------|---------|------|
| Vite | MIT | Builds the frontend bundle; only its output ships. |
| PyInstaller | GPL-2.0-WITH-exception | Linking exception permits distributing the produced executable under the project's own terms. PyInstaller itself is not redistributed inside the binary. |
| Inno Setup (`iscc`) | Permissive (jrsoftware, BSD-like) | Builds the Windows installer. Build tool only — never linked into or shipped inside the binary. |
| cryptography (Ed25519 signing) | Apache-2.0 / BSD-3-Clause | CI also uses it to *sign* the release assets. (It is a runtime dependency too — the app uses it to *verify* signatures; listed above.) |
| pytest, pytest-asyncio | MIT / Apache-2.0 | Test only |
| pip-licenses | MIT | Licence inventory tooling |
| ruff | MIT | Lint only |

## Model weights

The converted CTranslate2 Whisper models distributed by SYSTRAN are MIT; the
underlying OpenAI Whisper checkpoints are MIT. Model weights are not bundled;
faster-whisper downloads them on first use. No model-weight licence conflict
exists (spec §13.3).

## What ships with the binary

`packaging/pivot.spec` bundles `LICENSE`, `NOTICE`, this file and
`REBUILD-LGPL.md` with every build (spec §13.8), along with the full licence
texts:

- each runtime Python package's `*.dist-info` folder, which holds that
  package's own licence files (the lists are `RUNTIME_DISTS` and
  `TRANSITIVE_DISTS` in the spec; add new runtime dependencies to them);
- `licenses/LGPL-2.1.txt`, the LGPL-2.1 text for libsndfile, which soundfile
  doesn't ship itself;
- `licenses/Apache-2.0.txt`, for tokenizers, whose wheel has no licence file;
- onnxruntime's `LICENSE` and `ThirdPartyNotices.txt`, under
  `licenses/onnxruntime/`;
- React and React DOM's `LICENSE` files, under `licenses/react*/`.
