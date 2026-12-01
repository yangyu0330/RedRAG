"""Run the pinned native app with an explicit customer observer/adapter."""

from open_webui.main import app
from contextlib import asynccontextmanager
import json
from pathlib import Path
import native_hooks
import native_adapter
import native_state

native_hooks.install()
native_adapter.install(app)

native_lifespan=app.router.lifespan_context
@asynccontextmanager
async def lifespan(application):
    async with native_lifespan(application):
        await native_state.setup(json.loads(Path('/m5/config.json').read_text()))
        yield
app.router.lifespan_context=lifespan
