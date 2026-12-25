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
    ("POST", "/auth/register"),  # the sign-up form
    ("GET", "/categorias"),
    ("GET", "/preguntas"),
    ("GET", "/preguntas/random"),
}


def _routes(app):
    return {(method, route.path) for route in app.routes if isinstance(route, APIRoute) for method in route.methods}


# Everything else the app serves. None of these asks for a token, so a new one must be looked at.
OTHER_ROUTES = [
    ("Mount", "/uploads/profile_pictures"),
    ("Route", "/docs"),
    ("Route", "/docs/oauth2-redirect"),
    ("Route", "/openapi.json"),
    ("Route", "/redoc"),
]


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


def test_nothing_else_is_served(main):  # noqa: F811
    other = [(type(route).__name__, route.path) for route in main.app.routes if not isinstance(route, APIRoute)]
    assert sorted(other) == sorted(OTHER_ROUTES)


def test_the_public_reads_call_no_provider(main, anonymous):  # noqa: F811
    client, db, providers = anonymous
    rows = {main.Categoria: main.Categoria(id=1, nom="c"),
            main.Pregunta: main.Pregunta(id=1, text_pregunta="q", id_categoria=1)}

    def query_for(model):  # one made-up row each, so the reads run to the end
        query = MagicMock()
        query.filter.return_value = query.order_by.return_value = query
        query.all.return_value, query.first.return_value = [rows[model]], rows[model]
        return query

    db.query.side_effect = query_for
    for method, path in sorted(PUBLIC):
        if method == "GET":
            for params in ({}, {"categoria_id": 1}):
                response = client.get(path, params=params)
                if path == "/preguntas/random" and not params:
                    assert response.status_code == 422, response.status_code  # the category is required
                else:
                    assert response.status_code in (200, 307), (path, params, response.status_code)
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
