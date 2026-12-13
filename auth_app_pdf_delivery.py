"""Present PDF bytes already authorized for the current isolated app response."""

from base64 import b64encode
from collections.abc import Callable
from html import escape
from secrets import token_urlsafe

from achievement_pdf import PdfDownload, is_pdf_content
from auth_access import AccessDenied


def render_pdf_delivery(st, download: PdfDownload, verify_delivery: Callable[[], None]) -> None:
    """Send a client-local link instead of registering a server media URL."""
    if (
        type(download) is not PdfDownload or type(download.filename) is not str
        or not download.filename or not is_pdf_content(download.data)
    ):
        raise AccessDenied("PDFを安全に取得できません。")
    filename = escape(download.filename, quote=True)
    data = b64encode(download.data).decode("ascii")
    html = (
        # Each authorized response has a new message identity, even if the PDF is unchanged.
        f'<!doctype html><html lang="ja" data-delivery="{token_urlsafe(16)}"><head><meta charset="utf-8"></head>'
        '<body style="margin:0;font:16px system-ui,sans-serif">'
        f'<a download="{filename}" href="data:application/pdf;base64,{data}">'
        'PDFをダウンロード</a></body></html>'
    )
    # HTML through srcdoc goes to the current browser session without creating
    # a Streamlit media asset that a later request could fetch.
    verify_delivery()
    st.iframe(html, height=42)
