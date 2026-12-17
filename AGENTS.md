# Repository Guidelines

## Project Structure

EchoMind is a Python multi-agent customer support backend. `api/main.py` defines the FastAPI application. `agents/` handles orchestration and role-specific tools, while `core/` contains intent recognition, concurrency, and shared helpers. `tooling/` implements ChromaDB retrieval, tool execution, and MCP integration. Conversation memory, monitoring, and evaluation live in `memory/`, `monitor/`, and `evaluation/`. Keep business prompts in `skills/<role>/SKILL.md`, deployment settings in `config/`, tests in `tests/`, and documentation assets in `wiki/assets/`.

## Build and Run

Run these commands from the repository root.

- Keep existing .env and .env.langfuse files. Run `python scripts/init_langfuse.py` only if .env.langfuse is missing. Use `docker compose up -d --build --wait` for the workbench and Langfuse. Check readiness with `docker compose ps` and open Swagger at `http://localhost:8000/docs`.
- `python -m pip install -r requirements.txt` installs application and test dependencies.
- `python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload` runs the API locally with reload. Configure Redis and ChromaDB for host access before starting.

## Coding Style

Use four-space indentation, `snake_case` for functions and variables, and `PascalCase` for classes. Follow nearby type hints and async patterns. Keep routing logic in `agents/`, transport and retrieval in `tooling/`, and HTTP concerns in `api/`. Update the tool schema when its accepted arguments change.

## Testing

Run `python -m pytest -q`. Use `tests/test_*.py` and `test_*` function names. The suite uses pytest, pytest-asyncio, and fakeredis. Cover affected routing, tool failure, or conversation state behavior with focused tests. For real-service checks, run `docker compose exec -T backend python tests/verify_chat_atomic.py` against a running local stack.

## Commits and Pull Requests

Git history uses short summaries, with occasional prefixes such as `feat:`. Use a concise description of the change. In pull requests, explain behavior changes, list verification commands and results, and link a relevant issue when available. Use `.env.example` as the configuration template and keep credentials in the local `.env`.
