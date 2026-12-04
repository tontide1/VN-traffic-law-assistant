# Vietnamese Road Traffic Law Assistant

Domain vocabulary for a citation-grounded legal Q&A assistant covering Vietnamese road traffic order, safety, and road operations law.

## Legal Corpus

**Corpus** (*Kho văn bản*):
A versioned snapshot of Vietnamese road-traffic **Legal Documents**, their structured **Provisions**, **Chunks**, and **Legal Relations** captured at a specific point in time.
_Avoid_: Dataset, knowledge base

**Legal Document** (*Văn bản pháp luật*):
A single normative legal instrument (Law, Decree, Circular, or **Consolidated Document**) identified by its official document number and bearing a **Validity Status**.
_Avoid_: File, source doc

**Consolidated Document** (*Văn bản hợp nhất*):
A **Legal Document** that merges an original instrument with its subsequent amendments into one unified text indexed in place of the original.
_Avoid_: Merged doc, VBHN file

**Provision** (*Điều khoản / Dòng nút*):
A structural node in a **Legal Document**'s hierarchy (Chapter, Section, Article, Clause, Point, or Annex) carrying its text, parent link, and **Validity Status**.
_Avoid_: Node, paragraph, line

**Legal Address** (*Địa chỉ pháp lý*):
The canonical structural identifier locating a **Provision** within a **Legal Document** (Document number or alias to its **Consolidated Document**, Article, Clause including suffixed forms like `Khoản 2a`, and Point).
_Avoid_: Citation path, reference key

**Legal Relation** (*Quan hệ pháp lý*):
A directed link between two **Provisions** or two **Legal Documents** recording amendment, replacement, supplementation, repeal, consolidation, or cross-reference.
_Avoid_: Edge, link

**Validity Status** (*Trạng thái hiệu lực*):
The legal force of a **Legal Document** or **Provision** evaluated at the query date (Vietnam time): currently in force, amended in part, or repealed.
_Avoid_: Active flag, state

**Consolidated Amendment** (*Sửa đổi đã hợp nhất*):
An amendment link whose amending instrument is already merged into the target **Consolidated Document**, serving as provenance rather than an unapplied change.
_Avoid_: Active amendment, stale `via`

**Active Amendment** (*Sửa đổi hậu văn bản*):
An amendment link from an amending instrument issued after the target **Legal Document** (or **Consolidated Document**) that must be retrieved alongside the amended **Provision**.
_Avoid_: Consolidated amendment, footnote

**Future Effectivity** (*Hiệu lực tương lai*):
A scheduled effective date after the query date attached to an enacted **Provision** and the substantive **Provisions** it governs.
_Avoid_: Pending status, draft law

## Retrieval & Verification

**Chunk** (*Đoạn trích*):
A self-contained retrieval unit built from a **Provision** and its sub-tree within token bounds, prefixed with its ancestor **Lead-in**.
_Avoid_: Segment, window, passage

**Lead-in** (*Lời dẫn*):
The inherited structural header prepended to a **Chunk** — document label, Article title, and parent Clause lead-ins — so the **Chunk** remains legally intelligible in isolation.
_Avoid_: Prefix, metadata header

**Input Gate** (*Cổng vào*):
The mandatory entry stage of a **Turn** that rejects over-length, off-topic, or prompt-injection inputs, answers greetings directly, rewrites multi-turn follow-ups into standalone queries, and extracts explicit **Legal Addresses**.
_Avoid_: Router, classifier

**Query Normalization** (*Chuẩn hoá truy vấn*):
The curated mapping from everyday Vietnamese terms and abbreviations to verbatim legal terminology used to expand keyword retrieval without altering semantic queries.
_Avoid_: Synonym replacement, stemming

**Legal Structure Step** (*Bước cấu trúc pháp lý*):
The deterministic post-ranking stage that pins explicitly requested **Legal Addresses**, pulls **Active Amendments**, suppresses repealed **Provisions**, and attaches **Future Effectivity** notes within the hard **Evidence** cap.
_Avoid_: Post-processing, metadata filter

**Degraded Mode** (*Chế độ vận hành hạn chế*):
A fallback execution state of a **Turn** when a non-critical retrieval or reranking stage is unavailable, allowing the pipeline to proceed with reduced recall while keeping **Citation Check** enforced.
_Avoid_: Partial failure, soft error

**Evidence** (*Bằng chứng*):
The hard-capped, ordered list of **Chunks** selected after ranking and the **Legal Structure Step** that forms the sole factual basis permitted for answer generation.
_Avoid_: Context, retrieved docs, sources

**Citation Check** (*Kiểm trích dẫn*):
A deterministic verification matching a draft answer's citations and numbers against the verbatim text of its **Evidence**, yielding a verified answer, a **Warning Answer**, or a **Refusal**.
_Avoid_: Fact check, LLM judge

**Warning Answer** (*Trả lời có cảnh báo*):
An answer returned after retry when localized numeric or citation mismatches persist, explicitly marked with error spans for user verification against verbatim **Evidence**.
_Avoid_: Soft refusal, partial answer

**Refusal** (*Từ chối trả lời*):
A deliberate non-answer returned when a question is out of scope, unsafe, over budget, or fails **Citation Check** due to fabricated citations, ungrounded claims, or repealed **Provisions**.
_Avoid_: Error, fallback

## Interaction, Governance & Audit

**Turn** (*Lượt hỏi*):
A single user question paired with its **Evidence**, resulting answer or **Refusal**, and optional user feedback within a **Conversation**.
_Avoid_: Message, request

**Conversation** (*Hội thoại*):
An ordered sequence of **Turns** belonging to a guest session or registered account.
_Avoid_: Chat, thread, session

**Trace** (*Nhật ký truy vết*):
An immutable audit record of a **Turn** capturing executed stages, selected **Evidence**, **Citation Check** outcome, latency, and cost.
_Avoid_: Log, telemetry

**Citation Report** (*Báo lỗi trích dẫn*):
A user-submitted flag against a specific **Chunk** cited in a **Turn**, categorizing an alleged document number, article/clause, text mismatch, or expiry error for admin review.
_Avoid_: Bug report, feedback ticket

**Usage Quota** (*Hạn mức sử dụng*):
A per-client request cap (hourly per guest IP, daily per registered account) protecting capacity independently of monetary spend.
_Avoid_: Budget Guard

**Budget Guard** (*Giới hạn ngân sách*):
A pre-turn monetary spend ceiling evaluated atomically against recorded and reserved **Trace** spend that blocks external model calls and returns a budget **Refusal** once reached.
_Avoid_: Usage Quota, rate limit

**Role** (*Vai trò*):
The authorization tier assigned to an account — `user` (chat only), `admin` (read-only operations visibility), or `super_admin` (account management and provider key configuration).
_Avoid_: Permission flag, group

**Admin Session** (*Phiên quản trị*):
An isolated, time-bounded authentication session scoped exclusively to administrative operations and separate from standard chat login.
_Avoid_: User session, login token
