"""What a visitor without an account can reach. The public demo relies on this: it has no
account and no token, so every route that stores data or calls a provider must refuse it."""
import re
from unittest.mock import MagicMock

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from test_security import main  # noqa: F401  (fixture: main.py with ML, PDF and email stubbed)

# Adding a route here means a visitor without an account may call it.
PUBLIC = {
    ("GET", "/"),
    ("GET", "/health"),
    ("POST", "/auth/login"),
    ("POST", "/auth/register"),  # the login screen, never the demo; sends the welcome email
    ("GET", "/categorias"),
    ("GET", "/preguntas"),
    ("GET", "/preguntas/random"),
}


def _routes(app):
    return {(method, route.path) for route in app.routes if isinstance(route, APIRoute) for method in route.methods}


@pytest.fixture
def anonymous(main, monkeypatch):  # noqa: F811
    db = MagicMock()
    main.app.dependency_overrides[main.get_db] = lambda: db
    providers = {name: MagicMock() for name in
                 ("analyze_interview", "enviar_correu_benvinguda", "enviar_informe_per_correu", "generar_pdf_entrevista")}
    for name, mock in providers.items():
        monkeypatch.setattr(main, name, mock)
    yield TestClient(main.app, follow_redirects=False), db, providers
    main.app.dependency_overrides.clear()


def test_every_other_route_needs_a_token(main, anonymous):  # noqa: F811
    client, db, providers = anonymous
    routes = _routes(main.app)
    assert PUBLIC <= routes, "PUBLIC names a route that no longer exists"
    uploads = lambda: sorted(p for d in (main.UPLOAD_DIR, main.INTERVIEW_UPLOAD_DIR) for p in d.iterdir())  # noqa: E731
    before = uploads()
    for method, path in sorted(routes - PUBLIC):
        response = client.request(method, re.sub(r"{\w+}", "1", path))
        assert response.status_code == 401, (method, path, response.status_code)
    video = {"video": ("a.webm", b"x", "video/webm")}
    assert client.post("/analyze", data={"question": "q", "id_pregunta": "1"}, files=video).status_code == 401
    assert client.post("/usuarios/me/foto", files={"foto": ("a.png", b"\x89PNG\r\n\x1a\n", "image/png")}).status_code == 401
    assert uploads() == before
    db.add.assert_not_called()
    db.commit.assert_not_called()
    for name, mock in providers.items():
        assert not mock.called, name


def test_the_public_reads_call_no_provider(main, anonymous):  # noqa: F811
    client, db, providers = anonymous
    query = db.query.return_value
    query.filter.return_value = query.order_by.return_value = query
    query.all.return_value, query.first.return_value = [], None
    for method, path in sorted(PUBLIC):
        if method == "GET":
            response = client.get(path, params={"categoria_id": 1})
            assert response.status_code in (200, 307, 404), (path, response.status_code)
    db.add.assert_not_called()
    db.commit.assert_not_called()
    for name, mock in providers.items():
        assert not mock.called, name


def test_a_made_up_demo_token_is_refused(main, anonymous):  # noqa: F811
    client, _, providers = anonymous
    for token in ("demo", "dev-bypass-token", ""):
        response = client.post("/analyze", headers={"Authorization": f"Bearer {token}"},
                               data={"question": "q", "id_pregunta": "1"}, files={"video": ("a.webm", b"x", "video/webm")})
        assert response.status_code == 401
    assert not providers["analyze_interview"].called
