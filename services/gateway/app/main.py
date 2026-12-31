"""PRISM Gateway — the REST-API service.

Day 1: the cached binary RBAC gate + reverse proxy to the Register, forwarding verified
identity headers. The deliberate seam for future client-specific logic (composition,
per-client shaping, API versioning) so core services never fork per client.

Decision ladder per request (the agreed design):
    NONE   → 403 right here (never reaches the data plane)
    FULL   → forward + ``X-Authz-Decision: FULL``
    SCOPED → forward + ``X-Authz-Decision: SCOPED`` (the Register checks the assignment)
No ``X-User-Email``  → forward unchanged (machine caller; Register applies its own mode).
"""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from urllib.parse import unquote

import anyio
import httpx
from evam_backend_core.errors import register_exception_handlers
from evam_backend_core.internal_token import mint_internal_context
from evam_backend_core.logging import configure_logging, get_logger, request_id_ctx
from evam_backend_core.middleware import RequestContextMiddleware
from evam_backend_core.oidc import (
    OidcError,
    TokenVerifier,
    bearer_token,
    build_verifier,
)
from evam_backend_core.rbac_catalog import POLICY_VERSION
from fastapi import FastAPI, Request, Response
from fastapi.responses import ORJSONResponse, StreamingResponse

from app.chitti_proxy import proxy_chitti
from app.config import get_settings
from app.docs import SpecCache, edge_spec, swagger_html
from app.docs import upstreams as docs_upstreams
from app.resolver import AccessUnavailableError, Resolver, UserDeniedError
from app.routes_map import operation_for

log = get_logger("gateway")

# Hop-by-hop / recomputed headers never forwarded in either direction — PLUS every
# internal identity/authorization header. These are server-derived only: a client that
# injects X-Authz-Decision / X-Gateway-Auth / X-User-Roles must never have them
# survive the hop (with the gateway then stamping its valid secret on the forgery).
_SKIP_REQUEST_HEADERS = {"host", "content-length", "connection", "keep-alive",
                         "transfer-encoding", "upgrade", "expect",
                         "x-authz-decision", "x-gateway-auth", "x-user-email",
                         "x-user-id", "x-user-roles", "x-user-report-ids",
                         "x-user-reports", "x-internal-context",
                         # The client never presents a backend data-plane key. Strip whatever
                         # X-API-Key it sent so the gateway injects the correct scoped upstream
                         # credential itself. (The OIDC bearer in Authorization is preserved —
                         # ATLAS / orchestrator verify it themselves for defence in depth.)
                         "x-api-key",
                         # The tenant-admin credential is injected by the gateway for a
                         # verified Admin only — a client can never present its own.
                         "x-admin-key",
                         # Attribution-on-behalf-of is a claim only a NAMED SERVICE may
                         # make about a person it has itself verified (VocX, for the RM
                         # who dictated a capture). Forwarded from a browser it would let
                         # anyone file rows under a colleague's name.
                         "x-on-behalf-of", "x-chitti-presentation"}
_SKIP_RESPONSE_HEADERS = {"content-length", "connection", "keep-alive",
                          "transfer-encoding", "server", "date"}


# Paths whose upstream legitimately takes minutes rather than seconds. A speech capture
# is transcribed SYNCHRONOUSLY on CPU, and a multi-minute clip can decode for longer than
# that — so the shared 60s upstream timeout would abandon a recording the user has already
# made, and report it as an upstream failure they cannot act on. The CAM workbench is the
# same shape: the engine reads several documents and writes a long answer synchronously.
# The long window is scoped to these prefixes on purpose: a hung register call must never
# get minutes to hang.
_SLOW_PATHS = ("/vocx/v1/capture_audio", "/vocx/v1/capture", "/vocx/v1/vox/capture",
               "/vocx/v1/template_fill",
               "/orchestrator/v1/cam/",
               # Company 360: indexing a company's files, and a risk grade that reads
               # its financials (Sarvam OCR on a first read) then three model readings.
               "/orchestrator/v1/panorama/",
               # The all-firms sweep: four hundred terms fanned out across three news
               # sources. Minutes, legitimately — and cutting it short throws away a
               # scan that was working, which is exactly what the short budget did.
               "/pulse/v1/news/sweep",
               # The search agents' door: one report opens every link it cites before it
               # is filed (up to fifteen, some slow), and a batch carries ten reports. Cut
               # at the short budget the agent saw a 504 while PULSE went on filing, sent
               # the batch again and lost its counts. Judging every filed story again
               # grows with the book, the same way.
               "/pulse/v1/news/bot/",
               "/pulse/v1/news/monitor/recheck",
               # A generative answer waits on the Sarvam chat model (up to 120s). Uploads
               # are NOT here: ingestion is asynchronous, the upload itself returns at once.
               "/docrag/v1/query",
               # Studio (Admin): a chat answer at high reasoning effort, a scanned file
               # read through OCR, a long recording transcribed clip by clip.
               "/orchestrator/v1/studio/")

# Routes whose answer is written while it is read — a Studio chat reply, token by token.
# Relayed chunk by chunk instead of buffered whole, or the screen would sit blank for
# the minute the model takes and then show everything at once. Exact paths only:
# everything else keeps the buffered forward.
_STREAM_PATHS = frozenset({"/orchestrator/v1/studio/chat"})


# A company's documents as one zip, and a smaller copy of one (release 418): the Register
# reads every file, and re-draws scanned pages to make them fit a size. A long scan, or a
# whole company, takes longer than the short budget — which turned a download that was
# being made into "HTTP 502". Exactly these two routes; every other Register call still
# fails fast.
_SLOW_ROUTES = re.compile(r"^/v1/(documents/[^/]+/smaller|entities/[^/]+/documents/archive)$")


# A company's documents as one zip can be gigabytes (release 437). Passed on as it arrives,
# with its length, so the gateway never holds the whole file and the browser can say how far
# the download is.
_DOWNLOAD_ROUTES = re.compile(r"^/v1/entities/[^/]+/documents/archive$")


def _timeout_for(settings, full_path: str) -> float:  # noqa: ANN001
    """The upstream timeout for this path — the default, or the long one for a capture."""
    if any(full_path.startswith(p) for p in _SLOW_PATHS) or _SLOW_ROUTES.match(full_path):
        return max(settings.upstream_timeout_s, settings.slow_upstream_timeout_s)
    return settings.upstream_timeout_s


async def _relay(client: httpx.AsyncClient, request: httpx.Request, *,
                 keep_length: bool = False) -> Response:
    """Forward one request and stream its answer back as it arrives (``_STREAM_PATHS``).
    The upstream connection is closed when the answer ends or the browser goes away —
    a Stop pressed on screen stops the upstream call too. ``keep_length`` hands on the
    upstream's Content-Length (a file download: the bytes are passed on untouched)."""
    try:
        resp = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        return _problem(502, f"Upstream unreachable: {exc}")

    async def body():  # noqa: ANN202
        try:
            async for chunk in resp.aiter_raw():
                yield chunk
        finally:
            await resp.aclose()

    headers = {k: v for k, v in resp.headers.items()
               if k.lower() not in _SKIP_RESPONSE_HEADERS
               or (keep_length and k.lower() == "content-length")}
    return StreamingResponse(body(), status_code=resp.status_code, headers=headers)


def _is_tenant_admin_route(method: str, path: str) -> bool:
    """A tenant-administration route. The Register gates ALL of these — reads (GET/list)
    AND writes — on the admin credential, so the gateway injects it for a verified Admin on
    every method (a missing key on GET /v1/tenants was breaking production tenant reads)."""
    return method in ("GET", "POST", "PATCH", "DELETE") and (
        path == "/v1/tenants" or path.startswith("/v1/tenants/"))


def _route(settings, full_path: str) -> tuple[str, str, str]:  # noqa: ANN001
    """Map an inbound path to ``(upstream_base_url, injected_api_key, downstream_path)``.

    The gateway is the single trust boundary: it fronts EVERY service and routes by path
    prefix, stripping the prefix so each sub-service sees its own paths. A prefix whose URL
    is unconfigured (empty) falls through to the Register, so a partial deployment still
    works and nothing is reachable around the gateway."""
    prefixes = (
        # Access is the identity/RBAC service. Routing it here makes the WHOLE platform reachable
        # through the one public door (the ATLAS UI must manage users), while keeping the rule that
        # a client never presents a backend key — the gateway injects Access's own. Access still
        # enforces its Admin-only governance writes against the forwarded identity.
        ("/access", settings.access_url, settings.access_api_key),
        ("/atlas", settings.atlas_url, settings.atlas_api_key),
        ("/vocx", settings.vocx_url, settings.vocx_api_key),
        ("/pulse", settings.pulse_url, settings.pulse_api_key),
        ("/docrag", settings.docrag_url, settings.docrag_api_key),
        ("/orchestrator", settings.orchestrator_url, settings.orchestrator_api_key),
        ("/chitti", settings.chitti_url, settings.chitti_api_key),
    )
    for prefix, url, key in prefixes:
        if url and (full_path == prefix or full_path.startswith(prefix + "/")):
            return url, key, full_path[len(prefix):] or "/"
    return settings.register_url, settings.register_api_key, full_path


def _unsafe_path(full_path: str) -> str | None:
    """Why this path must not be routed, or None when it is plain.

    Every decision the gateway makes — is it on the bearer-less list, which role may
    call it, which service it goes to — is made on the path AS RECEIVED, while the HTTP
    client that forwards it tidies the URL first: ``/pulse/v1/news/bot/../monitor``
    passed the bot door's exemption and arrived at PULSE as ``/v1/news/monitor`` with
    PULSE's own key attached and no user. So a path that would be rewritten on the way
    out is refused before anything is decided on it: a ``.`` or ``..`` segment, an empty
    segment, a backslash, a ``?`` or ``#`` hidden in the path, or a control character.
    It is checked as received and again after each further round of percent-decoding
    (the server has already decoded once), so ``%2e%2e`` and ``%252e%252e`` read the
    same as ``..``. No route of any fronted service needs one of these.
    """
    seen = full_path
    for _ in range(4):
        if "\\" in seen:
            return "a backslash"
        if "?" in seen or "#" in seen:
            return "an encoded '?' or '#'"
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in seen):
            return "a control character"
        segments = seen.split("/")[1:]
        if any(seg in (".", "..") for seg in segments):
            return "a '.' or '..' segment"
        if any(seg == "" for seg in segments[:-1]):
            return "an empty segment"
        decoded = unquote(seen)
        if decoded == seen:
            return None
        seen = decoded
    return "too many layers of percent-encoding"


def _is_exempt(settings, full_path: str) -> bool:  # noqa: ANN001
    """Is this path on the bearer-less list? Exact entries match exactly; an
    entry ending in ``/*`` matches everything under that prefix."""
    for raw in settings.auth_exempt_paths.split(","):
        p = raw.strip()
        if not p:
            continue
        if p.endswith("/*"):
            if full_path.startswith(p[:-1]) and len(full_path) > len(p) - 1:
                return True
        elif full_path == p:
            return True
    return False


def _problem(status: int, detail: str) -> ORJSONResponse:
    # Title/type by status — a 401 must read as an auth refusal, not a broken upstream.
    kind, title = {
        400: ("bad_request", "Bad request"),
        401: ("unauthorized", "Authentication required"),
        403: ("forbidden", "Forbidden"),
        404: ("not_found", "Not found"),
        503: ("unavailable", "Service unavailable"),
    }.get(status, ("bad_gateway", "Upstream unavailable"))
    return ORJSONResponse(
        status_code=status,
        content={"error": {"type": kind, "title": title, "detail": detail}},
    )


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, json_logs=settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # noqa: ANN202
        app.state.client = httpx.AsyncClient(
            timeout=settings.upstream_timeout_s, verify=settings.tls_verify(),
        )
        app.state.resolver = Resolver(app.state.client)
        app.state.oidc = (
            build_verifier(
                app.state.client, issuer=settings.oidc_issuer,
                audience=settings.oidc_audience or None,
                issuers_spec=settings.oidc_issuers,
                email_claim=settings.oidc_email_claim,
                allowed_domains=settings.oidc_allowed_domains.split(",")))
        log.info("gateway_started", extra={"register": settings.register_url,
                                           "access": settings.access_url})
        yield
        await app.state.client.aclose()

    app = FastAPI(title="PRISM Gateway", version="0.1.0",
                  default_response_class=ORJSONResponse, lifespan=lifespan,
                  docs_url=None, redoc_url=None,
                  openapi_url="/openapi.json" if settings.docs_enabled else None)
    app.state.chitti_limiter = anyio.CapacityLimiter(settings.chitti_max_concurrent_requests)
    app.add_middleware(RequestContextMiddleware)
    if settings.cors_origin_list():
        # Cross-origin UI support (GATEWAY_CORS_ORIGINS). One implementation at the
        # single trust boundary covers every routed service. Bearer-header auth means
        # no cookies are ever in play, so allow_credentials stays False — an allowed
        # origin can ask, but every request still needs its own valid token.
        from starlette.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list(),
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["ETag", "X-Request-ID", "Idempotency-Replay",
                            # what a document download says about itself (the zip; a smaller copy)
                            "Content-Disposition", "X-Skipped", "X-Packed", "X-Not-Reached",
                            "X-Reached", "X-Bytes", "X-Original-Bytes", "X-How", "X-Name"],
            max_age=3600,
        )
    register_exception_handlers(app)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict:
        return {"status": "ok", "service": settings.app_name}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> dict:
        return {"status": "ready", "service": settings.app_name}

    if settings.docs_enabled:
        spec_cache = SpecCache()

        @app.get("/docs", include_in_schema=False)
        async def swagger_ui() -> Response:
            entries = [(name, f"/docs/specs/{key}.json")
                       for key, name, *_ in docs_upstreams(settings)]
            entries.append(("Gateway (composition)", "/docs/specs/gateway.json"))
            return Response(swagger_html(entries, primary=entries[0][0]),
                            media_type="text/html")

        @app.get("/docs/specs/{key}.json", include_in_schema=False)
        async def swagger_spec(key: str, request: Request) -> Response:
            if key == "gateway":
                return ORJSONResponse(edge_spec(request.app.openapi(), "", "PRISM Gateway"))
            row = next((r for r in docs_upstreams(settings) if r[0] == key), None)
            if row is None:
                return _problem(404, f"No routed service named '{key}'.")
            _, name, url, api_key, prefix = row
            try:
                spec = await spec_cache.get(request.app.state.client, key, url, api_key,
                                            prefix, f"PRISM {name}")
            except (httpx.HTTPError, ValueError) as exc:
                return _problem(502, f"{name} did not return its OpenAPI: {exc}")
            return ORJSONResponse(spec)

    @app.post("/gateway/cache/invalidate", include_in_schema=False)
    async def invalidate_cache(request: Request) -> dict:
        request.app.state.resolver.invalidate()
        return {"invalidated": True}

    @app.get("/v1/me", tags=["Composition"],
             summary="Identity + effective permissions + active assignments (composed)")
    async def me(request: Request) -> Response:
        """The composition pattern in miniature: identity facts from the Access service +
        assignments from the Register, one response for the UI."""
        tenant = request.headers.get("X-Tenant", settings.default_tenant_code)
        try:
            email = await _trusted_email(request)
        except OidcError as exc:
            return _problem(401, f"Invalid bearer token: {exc}")
        if not email:
            return _problem(403, "Authentication required (bearer token or X-User-Email).")
        try:
            user = await request.app.state.resolver.resolve(tenant, email)
        except UserDeniedError:
            return _problem(403, f"Unknown or inactive user '{email}'.")
        except AccessUnavailableError as exc:
            return _problem(502, f"Access service unavailable: {exc}")
        fwd_headers = _forward_headers(request, user, decision=None,
                                       method="GET", path="/v1/assignments",
                                       api_key=settings.register_api_key)
        resp = await request.app.state.client.get(
            f"{settings.register_url}/v1/assignments",
            params={"user_id": user.id},
            headers=fwd_headers,
        )
        assignments = resp.json() if resp.status_code == 200 else []
        return ORJSONResponse({
            "id": user.id, "email": user.email, "roles": user.roles,
            "views": user.views, "operations": user.operations,
            "matrix_version": user.version, "assignments": assignments,
        })

    async def _trusted_email(request: Request) -> str | None:
        """The caller's e-mail. When OIDC is configured (or ``require_auth`` is on) it
        comes ONLY from the VERIFIED bearer token — X-User-Email is never trusted, so a
        client cannot assert an identity. Header-trust applies ONLY in pure dev mode
        (no OIDC, no require_auth: a trusted mesh)."""
        verifier: TokenVerifier | None = request.app.state.oidc
        if verifier is None:
            if settings.require_auth:
                return None  # no token source configured but anonymous is refused
            return request.headers.get("X-User-Email")
        token = bearer_token(request.headers.get("Authorization"))
        if not token:
            return None
        ident = await verifier.verify(token)
        return ident.email

    def _forward_headers(request: Request, user, decision: str | None,  # noqa: ANN001
                         *, method: str | None = None, path: str | None = None,
                         operation: str | None = None,
                         api_key: str | None = None,
                         admin_key: str | None = None) -> dict[str, str]:
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in _SKIP_REQUEST_HEADERS}
        # A tokenless "Bearer " (Postman dev posture resolves {{token}} to empty; some
        # SDKs do the same) is not an identity — and httpx refuses to send a header
        # value with trailing whitespace, which would turn the whole request into a
        # 502 at the forward step. Normalise: strip, and drop a bare scheme entirely.
        auth = (headers.get("authorization") or "").strip()
        if "authorization" in headers:
            if not auth or auth.lower() in ("bearer", "basic"):
                del headers["authorization"]
            else:
                headers["authorization"] = auth
        # Inject the SCOPED service credential for the chosen upstream. The client's own
        # key was stripped above (_SKIP_REQUEST_HEADERS); each backend accepts only its own
        # key, so a leaked edge token can never be replayed against the data plane.
        if api_key:
            headers["X-API-Key"] = api_key
        # Inject the tenant-admin credential ONLY for a verified Admin on an admin route —
        # the browser never holds it (the client's own X-Admin-Key was stripped above).
        if admin_key:
            headers["X-Admin-Key"] = admin_key
        if user is not None:
            # Production channel: a SIGNED internal context carrying identity + the LIVE
            # effective matrix, BOUND to the downstream method + path so it cannot be
            # replayed against another route. The Register verifies the signature and
            # enforces from it — no static-secret forgery, no stale-matrix divergence.
            if settings.internal_signing_secret:
                headers["X-Internal-Context"] = mint_internal_context(
                    signing_key=settings.internal_signing_secret,
                    algorithm=settings.internal_signing_algorithm,
                    ttl_seconds=settings.internal_token_ttl_seconds,
                    tenant=request.headers.get("X-Tenant", settings.default_tenant_code),
                    email=user.email, user_id=str(user.id), roles=list(user.roles),
                    report_ids=[str(r["id"]) for r in user.reports],
                    report_emails=[r["email"] for r in user.reports],
                    effective_views=user.views, effective_operations=user.operations,
                    matrix_version=user.version, decision=decision,
                    method=method or request.method,
                    path=path or request.url.path, operation=operation,
                    policy_version=POLICY_VERSION, epoch=user.epoch,
                    kid=settings.internal_signing_kid)
            # Legacy header propagation (kept for dev / mixed rollout). When the signed
            # context is on, these are advisory only — the Register prefers the token.
            headers["X-User-Email"] = user.email
            headers["X-User-Id"] = str(user.id)
            headers["X-User-Roles"] = ",".join(user.roles)
            if user.reports:
                headers["X-User-Report-Ids"] = ",".join(str(r["id"]) for r in user.reports)
                headers["X-User-Reports"] = ",".join(r["email"] for r in user.reports)
        if decision is not None:
            headers["X-Authz-Decision"] = decision
        if settings.gateway_shared_secret:
            headers["X-Gateway-Auth"] = settings.gateway_shared_secret
        return headers

    @app.api_route("/{path:path}",
                   methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
                   include_in_schema=False)
    async def proxy(path: str, request: Request) -> Response:
        method = request.method
        full_path = "/" + path
        unsafe = _unsafe_path(full_path)
        if unsafe is not None:
            log.warning("gateway_path_refused", extra={"reason": unsafe, "method": method})
            return _problem(400, f"The request path is not accepted: it contains {unsafe}.")
        is_chitti = full_path == "/chitti" or full_path.startswith("/chitti/")
        tenant = request.headers.get("X-Tenant", settings.default_tenant_code)
        verifier: TokenVerifier | None = request.app.state.oidc
        if is_chitti:
            # Reserve this namespace: disabled/unknown Chitti routes never fall through
            # to Register. Even local chat requires a verified individual bearer.
            if (method, full_path) not in {
                ("GET", "/chitti/v1/models"),
                ("POST", "/chitti/v1/chat/completions"),
            }:
                return _problem(404, "Unknown Chitti route.")
            if verifier is None:
                return _problem(401, "Authentication required (Bearer token).")
            if not (settings.chitti_url and settings.chitti_api_key and settings.internal_signing_secret):
                return _problem(503, "Chitti is not configured.")
        try:
            email = await _trusted_email(request)
        except OidcError as exc:
            return _problem(401, f"Invalid bearer token: {exc}")
        # OIDC on (or require_auth) → no verified identity means 401, NOT a silent
        # machine-caller passthrough that would let an anonymous request reach the data.
        # Exception: the explicit exempt list (OAuth redirects arrive bearer-less).
        exempt = _is_exempt(settings, full_path)
        if not email and (is_chitti or ((verifier is not None or settings.require_auth) and not exempt)):
            return _problem(401, "Authentication required (Bearer token).")

        user = None
        decision: str | None = None
        if email:
            try:
                user = await request.app.state.resolver.resolve(tenant, email)
            except UserDeniedError:
                return _problem(403, f"Unknown or inactive user '{email}'.")
            except AccessUnavailableError as exc:
                return _problem(502, f"Access service unavailable: {exc}")

            operation = operation_for(method, full_path)
            if operation is not None:
                granted = user.operations.get(operation, "NONE")
                if granted == "NONE":
                    return _problem(
                        403,
                        f"Role(s) {user.roles} may not perform '{operation}'. "
                        f"(decided at the gateway)",
                    )
                decision = "FULL" if granted in ("FULL", "APPROVE") else "SCOPED"

        # Route by prefix to the fronted service, strip the prefix, and inject that
        # upstream's scoped credential. The signed internal context is bound to the
        # DOWNSTREAM (stripped) method + path so it can't be replayed on another route.
        base_url, api_key, downstream_path = _route(settings, full_path)
        upstream = f"{base_url}{downstream_path}"
        if is_chitti:
            headers = _forward_headers(request, user, decision,
                                       method=method, path=downstream_path, api_key=api_key)
            # The verified context is the identity on this hop; keep browser bearer
            # credentials at the Gateway and propagate its correlation ID explicitly.
            headers.pop("authorization", None)
            # X-Gateway-Auth is the STATIC secret the Register accepts as proof that
            # identity headers came through this gateway. Chitti runs on a separate
            # box outside that trust boundary: handing it the secret would let that
            # box forge any user's identity to the Register. The signed, path-bound
            # X-Internal-Context is the only delegation Chitti gets.
            headers.pop("X-Gateway-Auth", None)
            headers["x-request-id"] = request_id_ctx.get() or ""
            headers["x-tenant"] = tenant
            headers["x-chitti-presentation"] = "business"
            return await proxy_chitti(request, upstream, headers, settings)
        # Inject the tenant-admin credential only for a verified Admin on an admin route,
        # so the browser never possesses it (the internal trust boundary stays internal).
        admin_key = None
        if (settings.register_admin_api_key
                and _is_tenant_admin_route(method, downstream_path)
                and user is not None and "Admin" in set(user.roles)):
            admin_key = settings.register_admin_api_key
        body = await request.body()
        download = method == "GET" and bool(_DOWNLOAD_ROUTES.match(full_path))
        if full_path in _STREAM_PATHS or download:
            return await _relay(request.app.state.client, keep_length=download,
                                request=request.app.state.client.build_request(
                method, upstream, content=body, params=request.query_params,
                timeout=_timeout_for(settings, full_path),
                headers=_forward_headers(request, user, decision, method=method,
                                         path=downstream_path, api_key=api_key,
                                         admin_key=admin_key)))
        try:
            resp = await request.app.state.client.request(
                method, upstream, content=body,
                params=request.query_params,
                timeout=_timeout_for(settings, full_path),
                headers=_forward_headers(request, user, decision,
                                         method=method, path=downstream_path,
                                         api_key=api_key, admin_key=admin_key),
            )
        except httpx.HTTPError as exc:
            return _problem(502, f"Upstream unreachable: {exc}")
        out_headers = {k: v for k, v in resp.headers.items()
                       if k.lower() not in _SKIP_RESPONSE_HEADERS}
        return Response(content=resp.content, status_code=resp.status_code,
                        headers=out_headers)

    return app


app = create_app()
