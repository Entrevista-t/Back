import mimetypes
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from weasyprint import HTML, default_url_fetcher
from jinja2 import Environment, FileSystemLoader

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"

def safe_url_fetcher(url: str, *args, **kwargs) -> dict:
    """Allow only data: URIs and files inside TEMPLATE_DIR; refuse everything else."""
    scheme = url.split(":", 1)[0].lower()
    if scheme == "data":
        return default_url_fetcher(url, *args, **kwargs)
    parts = urlsplit(url)
    if scheme == "file" and parts.netloc in ("", "localhost"):
        # Open the path that was checked, so no second URL parser is involved
        path = Path(url2pathname(parts.path)).resolve()
        if path.is_relative_to(TEMPLATE_DIR) and path.is_file():
            return {"file_obj": path.open("rb"), "mime_type": mimetypes.guess_type(path.name)[0]}
    raise ValueError(f"Blocked URL in PDF report: {url}")

def render_report_html(dades: dict) -> str:
    # autoescape: names, questions, transcripts and LLM feedback are all untrusted
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=True)
    template = env.get_template('informe.html')
    
    # 🪄 Càlcul clau: Convertim WPM a un percentatge per a la barra visual
    wpm = dades.get("wpm", 0)
    # Considerem 160 WPM com el 100% de la barra
    dades["wpm_percent"] = min(100, int((wpm / 160) * 100))
    
    return template.render(dades)

def generar_pdf_entrevista(dades: dict) -> str:
    html_out = render_report_html(dades)

    with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp_file:
        ruta_pdf = tmp_file.name
        
    try:
        HTML(string=html_out, url_fetcher=safe_url_fetcher).write_pdf(ruta_pdf)
    except Exception:
        os.unlink(ruta_pdf)
        raise
    
    return ruta_pdf