"""FastAPI entry point. Account identity and external authorization are separate."""
from contextlib import asynccontextmanager
import logging
import asyncio
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from backend.source.api.routes import router
from backend.source.api.accounts import router as account_router
from backend.source.api.integrations import router as integration_router
from backend.source.dal.repositories.account_repository import AccountRepository
from backend.source.service.integrations.service import IntegrationService
from backend.source.service.agents.graph import conversation_graph
from backend.source.service.agents.investigation_graph import investigation_graph
from backend.source.service.agents.briefing.graph import briefing_graph
from backend.source.service.accounts.security import app_origin
from backend.source.dal.db_session import make_engine
from backend.source.utils import config

UI_DIST = config.ROOT / 'ui' / 'dist'
logger = logging.getLogger('hush')


def create_app(workspace=None):
    @asynccontextmanager
    async def lifespan(app):
        engine = None
        lock_engine = None
        if workspace is None:
            for warning in config.CONFIG_WARNINGS:
                logger.warning("Configuration: %s", warning)
            for issue in config.llm_issues():
                logger.warning("LLM configuration: %s", issue)
            if config.EMBEDDINGS != 'off':
                for issue in config.embedding_issues():
                    logger.warning("Embedding configuration: %s", issue)
        if workspace is None:
            # Validate the required orchestration runtime before accepting requests.
            conversation_graph()
            investigation_graph()
            briefing_graph()
            app_origin()
            if app_origin().startswith('https://'):
                from backend.source.service.accounts.notifications import validate_settings
                validate_settings()
                if not config.PASSWORD_BREACH_CHECK:
                    raise RuntimeError('Production requires password breach screening.')
            if bool(config.GOOGLE_CLIENT_ID) != bool(config.GOOGLE_CLIENT_SECRET):
                raise RuntimeError('Google identity configuration is incomplete.')
            if not 1<=config.SESSION_HOURS<=24 or not 5<=config.SESSION_IDLE_MINUTES<=120 or not 1<=config.REAUTH_MINUTES<=15 or not 60<=config.AUTH_RATE_WINDOW_SECONDS<=3600:
                raise RuntimeError('Invalid session lifetime configuration.')
            engine = make_engine()
            try:
                app_origin()
                app.state.engine = engine
                lock_engine = make_engine(pool_size=4, max_overflow=4, pool_timeout=2)
                app.state.accounts = AccountRepository(engine, lock_engine=lock_engine)
                app.state.integrations = IntegrationService(engine)
                app.state.workspace = None
                # Do not provision an anonymous workspace. Require the new migration.
                app.state.accounts.db.execute('SELECT id FROM users LIMIT 1')
                registered = {row[0] for row in app.state.accounts.db.execute('SELECT id FROM integrations')}
                if not set(app.state.integrations.providers) <= registered:
                    raise RuntimeError('Integration registry migration is required.')
                app.state.accounts.db.execute('SELECT status FROM authorization_requests LIMIT 1')
                app.state.accounts.db.execute('SELECT token_hash FROM account_tokens LIMIT 1')
                app.state.accounts.db.execute('SELECT id FROM notifications LIMIT 1')
                app.state.accounts.db.execute('SELECT task_id FROM workflow_tasks LIMIT 1')
                from backend.source.service.workflows.checkpoints import check_ready
                check_ready(config.DB_NAMESPACE)
            except Exception:
                engine.dispose()
                if lock_engine is not None:
                    lock_engine.dispose()
                raise RuntimeError('Could not open HUSH database. Check DATABASE_URL, run alembic upgrade head, and initialize checkpoints with python -m scripts.setup_workflows.') from None
        else:
            app.state.workspace = workspace
        stop=asyncio.Event(); task=None
        if workspace is None and config.SMTP_HOST and config.MAIL_FROM:
            from backend.source.service.notifications.email import validate_settings,DeliveryError
            from backend.source.service.notifications.service import worker
            try:
                validate_settings()
                task=asyncio.create_task(worker(engine,stop))
            except DeliveryError:
                logger.warning('Email delivery disabled: check SMTP and encryption configuration.')
        try:
            yield
        finally:
            if task is not None:
                stop.set()
                await task
            if engine is not None:
                engine.dispose()
            if lock_engine is not None:
                lock_engine.dispose()

    app = FastAPI(title='HUSH', version='2.1.0', lifespan=lifespan, **({'docs_url':None,'redoc_url':None,'openapi_url':None} if config.APP_URL.startswith('https://') else {}))
    app.include_router(account_router)
    app.include_router(integration_router)
    app.include_router(router)

    @app.middleware('http')
    async def response_security(request, call_next):
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
        if request.url.path.startswith('/p') or request.url.path == '/':
            response.headers['Cache-Control'] = 'no-store'
        if request.url.path.startswith('/p'):
            response.headers.setdefault('Content-Security-Policy', "default-src 'none'; frame-ancestors 'none'")
        if request.url.path == '/':
            response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        if config.APP_URL.startswith('https://'):
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
        return response

    @app.exception_handler(HTTPException)
    async def expected_error(request: Request, exc):
        return JSONResponse({'error': str(exc.detail)}, status_code=exc.status_code, headers={'Cache-Control':'no-store'})

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc):
        return JSONResponse({'error': 'Invalid request. Check the required fields and their lengths.'}, status_code=400)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc):
        logger.error('Request failed: %s', type(exc).__name__)
        return JSONResponse({'error': 'The request could not be completed. Try again shortly.'}, status_code=500)

    @app.get('/health')
    def health(request: Request):
        try:
            (request.app.state.workspace.projects_repo.db if request.app.state.workspace is not None else request.app.state.accounts.db).execute('SELECT 1')
            return {'ok': True, 'database': 'postgresql'}
        except Exception:
            return JSONResponse({'ok': False, 'database': 'unavailable'}, status_code=503)

    @app.get('/', include_in_schema=False)
    def home():
        path = UI_DIST / 'index.html'
        if path.is_file():
            return FileResponse(path)
        return JSONResponse({'app': 'HUSH', 'message': 'Run npm install and npm run dev in ui, or npm run build to serve the UI here.'})

    if (UI_DIST / 'assets').is_dir():
        app.mount('/assets', StaticFiles(directory=UI_DIST / 'assets'), name='assets')
    return app


class SafeAccessLog(logging.Filter):
    def filter(self, record):
        # Uvicorn's request line normally includes OAuth callback query secrets.
        if '/callback?' in record.getMessage():
            return False
        return True


logging.getLogger('uvicorn.access').addFilter(SafeAccessLog())
app = create_app()
