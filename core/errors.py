from __future__ import annotations


class FindocError(Exception):
    """带固定代码和建议动作的错误，调用方（包括 agent）按 code 决定下一步。"""

    def __init__(self, code: str, message: str, suggestion: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.suggestion = suggestion or SUGGESTIONS.get(code, "")

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "suggestion": self.suggestion}


SUGGESTIONS = {
    "BLOCKED_BY_SITE": "网站拒绝访问或需要登录，请手动下载文档后用 upload 上传",
    "NO_DOCUMENT_FOUND": "换一个更具体的页面链接（如公告列表页），或直接上传文档",
    "UNSUPPORTED_FORMAT": "转换为 PDF / DOCX / Markdown 后上传",
    "SCANNED_PDF": "该 PDF 为扫描件，暂不支持，请换文本版文档",
    "FILE_TOO_LARGE": "文档超过 50MB，请换更小的文档",
    "INVALID_URL": "只支持公网的 http/https 链接",
    "NETWORK_ERROR": "检查链接是否可访问，稍后重试",
    "LLM_ERROR": "稍后重试该步骤",
    "LLM_AUTH": "检查 .env 中的 DEEPSEEK_API_KEY",
    "INVALID_STATE": "执行 status 查看可用的下一步",
    "INVALID_INPUT": "检查命令参数",
    "RUN_NOT_FOUND": "检查 run_id 是否正确",
}
