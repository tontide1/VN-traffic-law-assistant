# Use a Tiered Citation Check Policy Instead of Blanket Refusal

When deterministic Citation Check fails on the first draft, the pipeline retries generation at most once with the specific error spans fed back into the prompt. If the retry still fails, severe violations — fabricated citation indices (`trich_dan_ngoai_bang_chung`), legal assertion sentences lacking any valid `[n]` citation (`cau_khong_trich_dan`), an answer with zero valid citations, or citing a repealed provision outside an explicit historical lookup — trigger a mandatory Refusal (`reason = "khong_dat_cong"`), whereas residual localized numeric or citation mismatches (`con_so_khong_khop`, `con_so_khong_trich_dan`) are returned as a Warning Answer (`answer_warning`) with exact character offsets highlighted for user verification against verbatim Evidence.

## Considered Options

- **Blanket refusal on any post-retry check error (original `ARCHITECTURE.md` §4.6 / Invariant #6)**: Maximizes strictness, but discards otherwise accurate answers over localized numeric formatting issues and leaves the frontend's `answer_warning` and inline highlight UX unused.

## Consequences

- Deterministic Citation Check only enforces structural/numeric groundability (not semantic entailment, which is evaluated offline via `Faithfulness`).
- Controlled numeric normalization excludes document numbers (`168/2024/NĐ-CP`), structural addresses (`Điều 6`, `Khoản 5`), and list markers from value matching, and normalizes leading zeros (`04` = `4`), thousand separators (`4.000.000` = `4000000`), Vietnamese/English decimals (`0,25` = `0.25`), currency units (`triệu`, `nghìn`/`ngàn`), and open ranges (`từ 4 đến 6 triệu đồng`).
- Draft text is normalized (`\r\n` -> `\n`) and stripped of non-BMP characters before computing `CheckError` `start`/`end` indices so Python code-point offsets match JavaScript UTF-16 indices in `frontend/src/lib/answerText.ts`.
- `ARCHITECTURE.md` §4.6 and Invariant #6 are updated to reflect this tiered policy.
