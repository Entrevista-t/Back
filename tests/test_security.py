"""Auth, ownership and upload checks, with the heavy ML/PDF/email modules stubbed."""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import jwt
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def main(tmp_path_factory):
    with pytest.MonkeyPatch.context() as mp:
        for name in ("interview_analyzer", "passlib", "passlib.context", "pdf_generator", "email_service"):
            mp.setitem(sys.modules, name, MagicMock())
        mp.setenv("DATABASE_URL", "sqlite://")
        mp.setenv("JWT_SECRET_KEY", "")
        mp.syspath_prepend(str(ROOT))
        mp.chdir(tmp_path_factory.mktemp("app"))  # main.py creates ./uploads
        import main
        yield main
        sys.modules.pop("main", None)


@pytest.fixture
def client(main):
    user = main.Usuari(id=1, nom="Test", email="a@example.com", data_creacio=datetime.now())
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = user
    main.app.dependency_overrides[main.get_db] = lambda: db
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def bearer(main, secret=None):
    claims = {"sub": "1", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}
    return {"Authorization": f"Bearer {jwt.encode(claims, secret or main.SECRET_KEY, algorithm='HS256')}"}


def test_token_signed_with_old_default_is_rejected(main, client):
    forged = bearer(main, "dev-only-insecure-default-change-in-production")
    assert client.get("/usuarios/me", headers=forged).status_code == 401
    assert client.get("/usuarios/me", headers=bearer(main)).status_code == 200


def test_user_detail_is_owner_only(main, client):
    assert client.get("/usuarios/1", headers=bearer(main)).status_code == 200
    assert client.get("/usuarios/2", headers=bearer(main)).status_code == 403


def test_test_pdf_needs_auth(client):
    assert client.get("/test-pdf").status_code == 401


@pytest.mark.parametrize("data, ext", [
    (b"\xff\xd8\xff\xe0", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"GIF89a", ".gif"),
    (b"RIFF\0\0\0\0WEBPVP8 ", ".webp"),
    (b"RIFF\0\0\0\0AVI LIST", None),
    (b"<html></html>", None),
    (b"", None),
])
def test_image_sniffing(main, data, ext):
    assert main.sniff_image_extension(data) == ext


def test_photo_upload_checks_content(main, client):
    def upload(name, body):
        return client.post("/usuarios/me/foto", headers=bearer(main), files={"foto": (name, body, "image/jpeg")})

    assert upload("a.jpg", b"<script></script>").status_code == 400
    response = upload("evil.html", b"\x89PNG\r\n\x1a\n<script>")
    assert response.status_code == 200
    assert response.json()["url_foto"].endswith(".png")


def test_video_content_types(main):
    for ok in (None, "video/webm", "video/mov", "video/x-msvideo", "application/octet-stream"):
        assert main.is_video_content_type(ok)
    for bad in ("text/html", "image/png", "application/json"):
        assert not main.is_video_content_type(bad)


def test_analyze_rejects_non_video_content_type(main, client):
    response = client.post(
        "/analyze", headers=bearer(main),
        data={"question": "q", "id_pregunta": "1"},
        files={"video": ("a.webm", b"x", "text/html")},
    )
    assert response.status_code == 400


def test_only_avatars_are_public(main, client):
    for directory in (main.UPLOAD_DIR, main.INTERVIEW_UPLOAD_DIR):
        (directory / "x.bin").write_bytes(b"x")
    assert client.get("/uploads/profile_pictures/x.bin").status_code == 200
    assert client.get("/uploads/interviews/x.bin").status_code == 404
    assert client.get("/uploads/profile_pictures/..%2Finterviews%2Fx.bin").status_code == 404


def test_user_listing_is_gone(main, client):
    assert client.get("/usuarios", headers=bearer(main)).status_code == 405


@pytest.mark.parametrize("stored", [
    "{rel}",
    "/uploads/profile_pictures/../../{rel}",
    "{absolute}",
])
def test_photo_upload_never_deletes_outside_upload_dir(main, client, stored):
    target = Path("main.py").resolve()  # cwd is the temporary app dir
    target.write_text("keep")
    user = main.app.dependency_overrides[main.get_db]().query().filter().first()
    user.url_foto = stored.format(rel="main.py", absolute=target.as_posix())
    response = client.post("/usuarios/me/foto", headers=bearer(main),
                           files={"foto": ("a.png", b"\x89PNG\r\n\x1a\n", "image/png")})
    assert response.status_code == 200
    assert target.read_text() == "keep"


def test_photo_upload_still_deletes_old_avatar(main, client):
    old = main.UPLOAD_DIR / "old.png"
    old.write_bytes(b"x")
    user = main.app.dependency_overrides[main.get_db]().query().filter().first()
    user.url_foto = "/uploads/profile_pictures/old.png"
    client.post("/usuarios/me/foto", headers=bearer(main),
                files={"foto": ("a.png", b"\x89PNG\r\n\x1a\n", "image/png")})
    assert not old.exists()


def test_patch_ignores_url_foto(main, client):
    response = client.patch("/usuarios/1", headers=bearer(main), json={"url_foto": "../../main.py"})
    assert response.status_code == 200
    assert response.json()["url_foto"] is None


@pytest.fixture
def pdf(monkeypatch):
    """The real pdf_generator, with WeasyPrint (needs native libraries) stubbed."""
    monkeypatch.setitem(sys.modules, "weasyprint", MagicMock())
    monkeypatch.delitem(sys.modules, "pdf_generator", raising=False)
    monkeypatch.syspath_prepend(str(ROOT))
    import pdf_generator
    yield pdf_generator
    sys.modules.pop("pdf_generator", None)


def test_report_escapes_untrusted_text(pdf):
    payload = "<link rel=attachment href=file:///proc/self/environ>"
    fields = ("nom_usuari", "pregunta", "transcripcio", "feedback_ia", "emocio_predominant", "data")
    numbers = ("score", "contingut", "fluidesa", "estructura", "seguretat", "lexic", "emocional", "wpm", "temps_parla")
    html = pdf.render_report_html({**dict.fromkeys(numbers, 50), **dict.fromkeys(fields, payload)})
    assert "<link" not in html
    assert "&lt;link rel=attachment" in html


@pytest.mark.parametrize("url", [
    "file:///proc/self/environ",
    "FILE:///etc/passwd",
    "http://example.com/x.png",
    "https://example.com/x.png",
    "ftp://example.com/x",
    "{templates}/../main.py",
    "{templates}/%2e%2e/main.py",
])
def test_url_fetcher_blocks(pdf, url):
    with pytest.raises(ValueError):
        pdf.safe_url_fetcher(url.format(templates=pdf.TEMPLATE_DIR.as_uri()))


def test_url_fetcher_allows_template_assets_and_data(pdf):
    result = pdf.safe_url_fetcher((pdf.TEMPLATE_DIR / "informe.html").as_uri())
    with result["file_obj"] as asset:
        assert asset.read()
    assert result["mime_type"] == "text/html"
    pdf.safe_url_fetcher("data:text/plain,ok")
    pdf.default_url_fetcher.assert_called_once_with("data:text/plain,ok")


@pytest.mark.parametrize("sender, extra", [
    ("enviar_correu_benvinguda", ()),
    ("enviar_informe_per_correu", ("missing.pdf",)),
])
def test_email_html_escapes_user_name(monkeypatch, sender, extra):
    resend = MagicMock()  # nothing is sent
    monkeypatch.setitem(sys.modules, "resend", resend)
    monkeypatch.delitem(sys.modules, "email_service", raising=False)
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.setenv("RESEND_API_KEY", "test")
    import email_service
    getattr(email_service, sender)("a@example.com", '<a href="https://evil.example">x</a><script>', *extra)
    sys.modules.pop("email_service")
    body = resend.Emails.send.call_args.args[0]["html"]
    assert "<a href=\"https://evil" not in body and "<script>" not in body
    assert "&lt;a href=" in body and "&lt;script&gt;" in body
