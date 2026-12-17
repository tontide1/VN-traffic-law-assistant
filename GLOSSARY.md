# Từ điển miền — Trợ lý Pháp luật Giao thông Đường bộ Việt Nam

Từ điển thuật ngữ chuẩn cho trợ lý hỏi–đáp pháp luật giao thông đường bộ Việt Nam có kiểm trích dẫn. Dùng đúng tên chuẩn trong tài liệu, ticket và code.

## Kho văn bản pháp luật

**Corpus** (*Kho văn bản*):
Bản chụp theo phiên bản gồm các **Văn bản pháp luật**, **Điều khoản**, **Đoạn trích** và **Quan hệ pháp lý** về giao thông đường bộ tại một thời điểm xác định.
_Tránh dùng_: Dataset, knowledge base

**Legal Document** (*Văn bản pháp luật*):
Một văn bản quy phạm pháp luật đơn lẻ (Luật, Nghị định, Thông tư hoặc **Văn bản hợp nhất**) được định danh bằng số hiệu chính thức và mang **Trạng thái hiệu lực**.
_Tránh dùng_: File, source doc

**Consolidated Document** (*Văn bản hợp nhất*):
**Văn bản pháp luật** gộp văn bản gốc cùng các văn bản sửa đổi, bổ sung sau đó thành một văn bản thống nhất để lập chỉ mục thay thế cho văn bản gốc.
_Tránh dùng_: Merged doc, VBHN file

**Provision** (*Điều khoản / Dòng nút*):
Một nút cấu trúc trong cây phân cấp của **Văn bản pháp luật** (Chương, Mục, Điều, Khoản, Điểm hoặc Phụ lục) mang nội dung, liên kết nút cha và **Trạng thái hiệu lực**.
_Tránh dùng_: Node, paragraph, line

**Legal Address** (*Địa chỉ pháp lý*):
Định danh cấu trúc chuẩn xác định vị trí một **Điều khoản** trong **Văn bản pháp luật** (số hiệu văn bản hoặc alias sang **Văn bản hợp nhất**, Điều, Khoản kể cả dạng hậu tố như `Khoản 2a`, và Điểm).
_Tránh dùng_: Citation path, reference key

**Legal Relation** (*Quan hệ pháp lý*):
Liên kết có hướng giữa hai **Điều khoản** hoặc hai **Văn bản pháp luật** ghi nhận quan hệ sửa đổi, thay thế, bổ sung, bãi bỏ, hợp nhất hoặc tham chiếu chéo.
_Tránh dùng_: Edge, link

**Validity Status** (*Trạng thái hiệu lực*):
Hiệu lực pháp lý của **Văn bản pháp luật** hoặc **Điều khoản** tại ngày truy vấn (giờ Việt Nam): đang còn hiệu lực (`con_hieu_luc`), bị sửa đổi một phần (`bi_sua_doi`), hoặc bị bãi bỏ (`bi_bai_bo`).
_Tránh dùng_: Active flag, state

**Consolidated Amendment** (*Sửa đổi đã hợp nhất*):
Liên kết sửa đổi mà văn bản sửa đổi đã được hợp nhất vào **Văn bản hợp nhất** đích, chỉ đóng vai trò ghi nhận xuất xứ (provenance) chứ không phải thay đổi chưa áp dụng.
_Tránh dùng_: Active amendment, stale `via`

**Active Amendment** (*Sửa đổi hậu văn bản*):
Liên kết sửa đổi từ văn bản ban hành sau **Văn bản pháp luật** (hoặc **Văn bản hợp nhất**) đích, bắt buộc phải kéo kèm khi truy xuất **Điều khoản** bị sửa đổi.
_Tránh dùng_: Consolidated amendment, footnote

**Future Effectivity** (*Hiệu lực tương lai*):
Mốc ngày có hiệu lực nằm sau ngày truy vấn, gắn lên **Điều khoản** quy định hiệu lực và các **Điều khoản** nội dung chịu sự chi phối của nó.
_Tránh dùng_: Pending status, draft law

## Truy hồi và Kiểm chứng

**Chunk** (*Đoạn trích*):
Đơn vị truy hồi độc lập tạo từ một **Điều khoản** và cây con của nó trong giới hạn token, luôn ghép kèm **Lời dẫn** của các nút cha.
_Tránh dùng_: Segment, window, passage

**Lead-in** (*Lời dẫn*):
Phần đầu cấu trúc kế thừa gắn trước mỗi **Đoạn trích** — nhãn văn bản, tiêu đề Điều và lời dẫn Khoản cha — để đọc tách rời vẫn hiểu đúng ngữ cảnh pháp lý.
_Tránh dùng_: Prefix, metadata header

**Input Gate** (*Cổng vào*):
Chặng bắt buộc đầu mỗi **Lượt hỏi** nhằm từ chối câu quá dài, ngoài chủ đề hoặc prompt injection; trả lời trực tiếp câu xã giao; viết lại câu hỏi nối tiếp đa lượt thành truy vấn độc lập; và trích **Địa chỉ pháp lý** tường minh.
_Tránh dùng_: Router, classifier

**Query Normalization** (*Chuẩn hoá truy vấn*):
Bảng ánh xạ đã kiểm duyệt từ cách gọi đời thường và từ viết tắt sang thuật ngữ pháp lý nguyên văn, dùng để mở rộng nhánh tìm kiếm từ khoá mà không làm sai lệch truy vấn ngữ nghĩa.
_Tránh dùng_: Synonym replacement, stemming

**Legal Structure Step** (*Bước cấu trúc pháp lý*):
Chặng hậu xếp hạng tất định dùng để ghim **Địa chỉ pháp lý** được hỏi đích danh, kéo **Sửa đổi hậu văn bản**, chặn **Điều khoản** đã bãi bỏ và gắn ghi chú **Hiệu lực tương lai** trong trần cứng **Bằng chứng**.
_Tránh dùng_: Post-processing, metadata filter

**Degraded Mode** (*Chế độ vận hành hạn chế*):
Trạng thái dự phòng của **Lượt hỏi** khi một chặng truy hồi hoặc xếp hạng lại không khả dụng, cho phép đường ống tiếp tục chạy với độ phủ giảm nhưng vẫn giữ nguyên bắt buộc **Kiểm trích dẫn**.
_Tránh dùng_: Partial failure, soft error

**Evidence** (*Bằng chứng*):
Danh sách **Đoạn trích** có thứ tự và trần cứng (tối đa 10) được chốt sau bước xếp hạng và **Bước cấu trúc pháp lý**, là nguồn dữ kiện duy nhất được phép dùng để sinh câu trả lời.
_Tránh dùng_: Context, retrieved docs, sources

**Citation Check** (*Kiểm trích dẫn*):
Bước đối chiếu tất định giữa bản nháp câu trả lời (chỉ số trích dẫn và con số) với nguyên văn **Bằng chứng**, cho ra câu trả lời đạt chuẩn, **Trả lời có cảnh báo**, hoặc **Từ chối trả lời**.
_Tránh dùng_: Fact check, LLM judge

**Warning Answer** (*Trả lời có cảnh báo*):
Câu trả lời trả về sau khi đã thử sinh lại mà vẫn còn sai lệch/thiếu trích dẫn con số cục bộ, được đánh dấu rõ vị trí lỗi để người dùng tự đối chiếu với **Bằng chứng** nguyên văn.
_Tránh dùng_: Soft refusal, partial answer

**Refusal** (*Từ chối trả lời*):
Phản hồi không trả lời có chủ đích khi câu hỏi ngoài phạm vi, không an toàn, vượt ngân sách, hoặc trượt **Kiểm trích dẫn** do bịa chỉ số, khẳng định không căn cứ hay trích **Điều khoản** đã bãi bỏ.
_Tránh dùng_: Error, fallback

## Tương tác, Quản trị và Kiểm toán

**Turn** (*Lượt hỏi*):
Một câu hỏi của người dùng đi kèm **Bằng chứng**, câu trả lời hoặc **Từ chối trả lời**, và phản hồi đánh giá (nếu có) trong một **Hội thoại**.
_Tránh dùng_: Message, request

**Conversation** (*Hội thoại*):
Chuỗi **Lượt hỏi** có thứ tự thuộc về một phiên khách (guest) hoặc tài khoản đã đăng ký.
_Tránh dùng_: Chat, thread, session

**Trace** (*Nhật ký truy vết*):
Bản ghi kiểm toán bất biến của một **Lượt hỏi**, lưu các chặng đã chạy, **Bằng chứng** đã chọn, kết quả **Kiểm trích dẫn**, độ trễ và chi phí.
_Tránh dùng_: Log, telemetry

**Citation Report** (*Báo lỗi trích dẫn*):
Báo cáo do người dùng gửi gắn vào một **Đoạn trích** cụ thể trong **Lượt hỏi**, phân loại lỗi số hiệu văn bản, điều/khoản, sai nội dung hoặc hết hiệu lực để quản trị viên xem xét.
_Tránh dùng_: Bug report, feedback ticket

**Usage Quota** (*Hạn mức sử dụng*):
Giới hạn số lượt yêu cầu theo từng client (theo giờ/IP cho khách, theo ngày cho tài khoản) để bảo vệ năng lực phục vụ, độc lập với chi phí tiền.
_Tránh dùng_: Budget Guard

**Budget Guard** (*Giới hạn ngân sách*):
Trần chi tiêu tiền mềm theo ngày được kiểm tra và đặt giữ nguyên tử một lần mỗi lượt trước khi phát sinh chi phí model ngoài, dựa trên tổng chi phí đã ghi và đang đặt giữ trên sổ chi tiêu chung; chạm trần sẽ trả **Từ chối trả lời** do hết ngân sách đối với **Lượt hỏi** chat hoặc bỏ qua bước xếp lại (vào **Chế độ vận hành hạn chế**) đối với **Lượt gọi công cụ MCP**.
_Tránh dùng_: Usage Quota, rate limit

**Role** (*Vai trò*):
Cấp phân quyền gắn cho tài khoản — `user` (chỉ hỏi đáp), `admin` (xem vận hành, chỉ đọc) hoặc `super_admin` (quản lý tài khoản và cấu hình khoá nhà cung cấp).
_Tránh dùng_: Permission flag, group

**Admin Session** (*Phiên quản trị*):
Phiên xác thực tách biệt, giới hạn thời gian, chỉ có hiệu lực cho các thao tác quản trị và độc lập với phiên đăng nhập chat thông thường.
_Tránh dùng_: User session, login token

**MCP Tool Call** (*Lượt gọi công cụ MCP*):
Một lệnh gọi công cụ (`tools/call`) do trợ lý AI bên ngoài gửi qua giao thức MCP (không tính bước bắt tay khởi tạo hay liệt kê danh sách công cụ), trả về **Bằng chứng**, **Điều khoản**, danh mục văn bản, siêu dữ liệu hoặc mã lỗi có cấu trúc — không chạy **Cổng vào** bằng mô hình hay **Kiểm trích dẫn** và chịu **Hạn mức sử dụng** tách biệt với **Lượt hỏi**.
_Tránh dùng_: MCP turn, remote chat

**OAuth Connection** (*Kết nối OAuth MCP*):
Một lần cấp quyền (`grant`) gắn một tài khoản người dùng với một client MCP, tài nguyên đích (`resource`) và phạm vi quyền (`scope`) cụ thể, độc lập với phiên đăng nhập web và các lần xoay vòng token; bị thu hồi tức thì khi người dùng tự thu hồi, đổi/đặt lại mật khẩu hoặc tài khoản bị khoá.
_Tránh dùng_: API session, cookie login
