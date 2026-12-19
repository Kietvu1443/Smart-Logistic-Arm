# QR Payload Shortening — Backward-Compatible Migration Proposal

> **Status:** Proposal only (Phase 4A). **Not implemented.** No existing identifier, URL format, database schema, or API contract has been changed.

## 1. Current Contract & Physical Geometry

Canonical payload (`backend/app/qr_contract.py`):

```
https://kiloarm.qd.je/p/PKG-XXXXXXXXXXXX   (40 chars, mixed-case -> QR Byte mode)
https://qr.example.test/p/PKG-XXXXXXXXXXXX (42 chars, test namespace -> QR Byte mode)
```

- Alphabet for `XXXXXXXXXXXX`: Crockford Base32 (`0-9 A-H J-K M-N P-T V-Z`), 12 chars = **60 bits** of entropy.
- Because the scheme, host, and `/p/` prefix are lowercase, ISO/IEC 18004 selects **Byte mode** (8 bits/char).

Current symbol sizes (`border=4` quiet zone):

| ECC Level | Error Tolerance | QR Version | Matrix (`N×N`) | Total incl. QZ (`N+8`) | Module @ 30 mm | Module @ 40 mm | Module @ 50 mm |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **M** | ~15% | V3 | 29×29 | 37 | 0.811 mm | 1.081 mm | 1.351 mm |
| **Q** | ~25% | V4 | 33×33 | 41 | 0.732 mm | 0.976 mm | 1.220 mm |
| **H** | ~30% | V5 | 37×37 | 45 | 0.667 mm | 0.889 mm | 1.111 mm |

## 2. Candidate Shortened Encodings

QR **Alphanumeric mode** (45-char set: `0-9`, `A-Z`, space, `$%*+-./:`) packs characters at **5.5 bits/char** instead of 8 bits/char — a **31% bit reduction** before even shortening the text.

| Option | Example Payload | Length & Mode | V (M / Q / H) | Module @ 30 mm (H) | Smartphone Browser Scan? |
| --- | --- | --- | --- | --- | --- |
| **Current** | `https://kiloarm.qd.je/p/PKG-7K4M9X2D8R6T` | 40 chars, Byte | V3 / V4 / V5 | 0.667 mm (37×37) | Yes |
| **A — Uppercase URL** | `HTTPS://KILOARM.QD.JE/P/PKG-7K4M9X2D8R6T` | 40 chars, Alphanum | V2 / V3 / V3 | 0.811 mm (29×29, **+22%**) | Yes (if route handles `/P/` case-insensitively) |
| **B — Short host + drop `PKG-` in URL** | `https://k.qd.je/p/7K4M9X2D8R6T` | 30 chars, Byte | V2 / V3 / V4 | 0.732 mm (33×33, **+10%**) | Yes (requires owning `k.qd.je` + mapping to `PKG-…`) |
| **B+ — Uppercase short URL** | `HTTPS://K.QD.JE/P/7K4M9X2D8R6T` | 30 chars, Alphanum | V2 / V2 / V3 | 0.811 mm (29×29, **+22%**) | Yes (with `/P/` handler + `k.qd.je`) |
| **C — Compact non-URL token** | `KA1:7K4M9X2D8R6T` | 16 chars, Alphanum | V1 / V1 / V2 | 0.909 mm (25×25, **+36%**) | **No** (proprietary app/camera only) |

> **Geometry note:** Option A alone (uppercase Alphanumeric) drops **ECC-H from V5 (37×37) to V3 (29×29)** — making each module at 30 mm **as large as the current ECC-M** while keeping full 30% error correction, without changing the domain name or losing 60-bit parcel ID entropy.

## 3. Recommended Phased Backward-Compatible Migration

If real-photo benchmarks in **Phase 4B** show module size is a bottleneck on 30 mm labels:

1. **Stage 1 — Dual-parse readers (zero label changes):**
   - Extend `extract_public_id()` (behind explicit config flag) to accept **both** the canonical lowercase format and the chosen new format, always normalizing to the existing canonical `PKG-XXXXXXXXXXXX` database `public_id`.
   - Keep strict hostname allow-listing (no wildcards, no redirects, no query/fragment/userinfo).
   - Deploy server `/P/{id}` case-insensitive handler (Option A) returning the same lookup view (no 30x redirect chain needed for API clients; browser scanners open directly).
2. **Stage 2 — Opt-in printing for new parcels only:**
   - Add an explicit `label_format` column (e.g., `v1_url`, `v2_alphanum_url`) in a future Alembic migration **only if** historical reprint parity is required.
   - Keep reprints of existing parcels byte-for-byte on their original format unless explicitly opted in.
   - Keep `qr.example.test` / `QR.EXAMPLE.TEST` strictly isolated from production hostnames.
3. **Stage 3 — Deprecation (optional, long-term):**
   - Only remove v1 generation after all physical parcels carrying v1 labels leave circulation. Retain v1 **parsing** indefinitely for historical lookups and reprints.

## 4. Risks & Mitigations

| Risk | Severity | Mitigation |
| --- | --- | --- |
| **RFC 3986 path case-sensitivity** (`HTTPS://.../P/...` may 404 on strict routers) | High | Test and deploy explicit `/P/` (and `/p/`) routing before printing any uppercase QR. |
| **Non-URL token (Option C) breaks phone scanning** | Medium | Prefer Option A or B+ so standard smartphone cameras still resolve the label URL. |
| **Namespace / host confusion (`qr.example.test` vs prod)** | High | Keep exact hostname equality checks in `validate_payload` / `extract_public_id`; reject mismatched hosts as `INVALID_PAYLOAD`. |
| **Mixed-fleet scanners during rollout** | High | Always deploy Stage 1 dual-parse readers to **all** endpoints (HMI Cam 2, Web Pilot, Brain) before emitting any new format. |
| **SSRF / open-redirect via decoded URL** | High | Never fetch or follow decoded URLs from camera scanners; only extract and regex-validate `public_id`, then call the configured backend API with `allow_redirects=False`. |
| **Reprint drift / missing historical metadata** | Medium | Today `Parcel` stores no label-style or format column. Record format/style metadata in DB before migrating defaults so reprints stay deterministic. |
| **ID entropy collision** | Low | Keep the full 12-char Crockford Base32 identifier (60 bits) unchanged in all options; never truncate the random suffix. |
| **Center logo geometry on V1/V2** | Low | V1 (21×21) and V2 (25×25) have tighter finder/alignment clearance; keep logo **OFF** by default (or verify `logo_options()` returns safe coordinates). |
