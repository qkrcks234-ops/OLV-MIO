"""Run the development backend with installed assets on a separate loopback port."""

import argparse
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from prompts import prompt_loader

from src.open_llm_vtuber.config_manager import read_yaml, validate_config
from src.open_llm_vtuber.live2d_model import Live2dModel
from src.open_llm_vtuber.agent.ollama_models import OllamaModels
from src.open_llm_vtuber.agent.stateless_llm.ollama_llm import OllamaLLM
from src.open_llm_vtuber.mcpp.server_registry import ServerRegistry
from src.open_llm_vtuber.routes import init_client_ws_route
from src.open_llm_vtuber.server import AvatarStaticFiles, CORSStaticFiles
from src.open_llm_vtuber.service_context import ServiceContext


ROOT = Path(__file__).resolve().parent
DEFAULT_INSTALL = ROOT.parent.with_name("Open-LLM-VTuber")
DEFAULT_MCP_CONFIG = ROOT / "mio_mcp_servers.json"


def make_app(
    install: Path, config_file: Path, frontend: Path, ollama_url: str | None,
    tts_url: str | None, no_asr: bool, mcp_config: Path = DEFAULT_MCP_CONFIG,
    use_mcp: bool = True,
):
    config_data = read_yaml(str(config_file))
    character = config_data["character_config"]
    prompts = config_data["system_config"]["tool_prompts"]
    if (character["live2d_model_name"] == "alexia"
            and prompts.get("live2d_expression_prompt") == "mio_plain_dialogue"):
        character["persona_prompt"] = prompt_loader.load_persona("mio").rstrip() + "\n\n"
        prompts["live2d_expression_prompt"] = "mio_dialogue_common"
    asr_options = character["asr_config"].get("sherpa_onnx_asr", {})
    for key, value in asr_options.items():
        if isinstance(value, str) and Path(value).parts[:1] == ("models",):
            asr_options[key] = str(install / value)
    agent_config = character["agent_config"]
    ollama = agent_config["llm_configs"]["ollama_llm"]
    # The development process uses the same Ollama service as the installed app.
    ollama["unload_at_exit"] = False
    if ollama_url:
        ollama["base_url"] = ollama_url
    if tts_url:
        character["tts_config"]["gpt_sovits_tts"]["api_url"] = tts_url

    mcp_config = mcp_config.resolve()
    registry = ServerRegistry(mcp_config) if use_mcp else None
    basic = agent_config["agent_settings"]["basic_memory_agent"]
    basic["use_mcpp"] = use_mcp
    basic["mcp_enabled_servers"] = list(registry.servers) if registry else []
    config = validate_config(config_data)

    class DevelopmentContext(ServiceContext):
        def init_live2d(self, live2d_model_name: str) -> None:
            self.live2d_model = Live2dModel(
                live2d_model_name, model_dict_path=str(install / "model_dict.json"),
                alexia_appearance=True,
            )

        def init_asr(self, asr_config) -> None:
            if not no_asr:
                super().init_asr(asr_config)

    context = DevelopmentContext(mcp_config)
    context.mcp_server_registery = registry
    models = None
    ollama_config = config.character_config.agent_config.llm_configs.ollama_llm
    if basic["llm_provider"] == "ollama_llm":
        options = ollama_config.model_dump(exclude={"interrupt_method"})
        context.managed_ollama = OllamaLLM(**options, preload=False)
        models = OllamaModels(context.managed_ollama, ROOT / "mio_llm_selection.json")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            await context.load_from_config(config)
            if models:
                await models.initialize()
            yield
        finally:
            await context.close()

    app = FastAPI(title="MIO appearance development", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(init_client_ws_route(context, models))

    cache = ROOT / "cache"
    cache.mkdir(exist_ok=True)
    app.mount("/cache", CORSStaticFiles(directory=cache))
    app.mount("/live2d-models", CORSStaticFiles(directory=install / "live2d-models"))
    app.mount("/bg", CORSStaticFiles(directory=install / "backgrounds"))
    app.mount("/avatars", AvatarStaticFiles(directory=install / "avatars"))
    app.mount("/", CORSStaticFiles(directory=frontend, html=True))
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", type=Path, default=DEFAULT_INSTALL)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--mcp-config", type=Path, default=DEFAULT_MCP_CONFIG)
    parser.add_argument("--no-mcp", action="store_true", help="Disable development MCP")
    parser.add_argument("--frontend", type=Path, default=ROOT.parent / "dist" / "web")
    parser.add_argument("--port", type=int, default=12394)
    parser.add_argument("--ollama-url")
    parser.add_argument("--tts-url")
    parser.add_argument("--no-asr", action="store_true", help="Use text input during development")
    options = parser.parse_args()

    install = options.install.resolve()
    config_file = options.config.resolve() if options.config else install / "conf.yaml"
    frontend = options.frontend.resolve()
    mcp_config = options.mcp_config.resolve()
    os.chdir(ROOT)
    logger.remove()
    logger.add(sys.stderr, level="INFO", filter=lambda record: (
        not record["extra"].get("private_document") or record["extra"].get("public_web_query")
    ))
    app = make_app(
        install, config_file, frontend, options.ollama_url, options.tts_url,
        options.no_asr, mcp_config=mcp_config, use_mcp=not options.no_mcp,
    )
    uvicorn.run(app, host="127.0.0.1", port=options.port)


if __name__ == "__main__":
    main()
