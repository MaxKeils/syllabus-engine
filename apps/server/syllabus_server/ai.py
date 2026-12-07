"""Local model settings and providers for the teacher."""
from __future__ import annotations

import base64
import ctypes
import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import SplitResult, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pydantic import BaseModel, SecretStr

from . import claude
from .settings import data_dir

Provider = Literal["claude", "codex", "api"]
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_settings_lock = threading.Lock()


class ProviderError(RuntimeError):
    pass


class AISettings(BaseModel):
    provider: Provider = "claude"
    base_url: str = ""
    model: str = ""
    protected_key: str = ""


class SettingsUpdate(BaseModel):
    provider: Provider
    base_url: str = ""
    model: str = ""
    api_key: SecretStr | None = None


def _protect_key(data: bytes, *, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        # The settings file is created with mode 0600 on Unix.
        return data

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    target = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(Blob)]
    operation.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ProviderError("Windows не смог защитить или прочитать сохранённый API-ключ.")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel32.LocalFree(target.data)


def load_settings() -> AISettings:
    try:
        return AISettings.model_validate_json((data_dir() / "ai-settings.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return AISettings()
    except (OSError, ValueError) as exc:
        raise ProviderError("Не удалось прочитать настройки ИИ-модели.") from exc


def parse_endpoint(value: str) -> SplitResult:
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as exc:
        raise ValueError("Введите корректный адрес API.") from exc
    if (not url.hostname or url.username is not None or url.password is not None or url.query or url.fragment
            or any(c.isspace() or c == "\\" for c in value) or port == 0):
        raise ValueError("Введите адрес API без логина, параметров запроса и фрагмента.")
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in LOOPBACK_HOSTS):
        raise ValueError("Используйте HTTPS для внешнего API или HTTP для сервера на этом компьютере.")
    return url


def save_settings(update: SettingsUpdate) -> AISettings:
    key = update.api_key.get_secret_value().strip() if update.api_key is not None else None
    if key is not None and (len(key) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in key)):
        raise ValueError("Проверьте формат API-ключа.")
    with _settings_lock:
        current = load_settings()
        settings = current.model_copy(update={"provider": update.provider})
        if update.provider == "api":
            base_url, model = update.base_url.strip().rstrip("/"), update.model.strip()
            if not model or len(model) > 250 or len(base_url) > 1000:
                raise ValueError("Укажите адрес API и идентификатор модели.")
            url = parse_endpoint(base_url)
            previous = urlsplit(current.base_url)
            same_origin = (url.scheme, url.netloc) == (previous.scheme, previous.netloc)
            protected_key = current.protected_key if same_origin else ""
            if key is not None:
                protected_key = base64.b64encode(_protect_key(key.encode("utf-8"))).decode("ascii") if key else ""
            if not protected_key and url.hostname not in LOOPBACK_HOSTS and key != "":
                raise ValueError("Введите API-ключ для указанного провайдера.")
            settings = AISettings(provider="api", base_url=base_url, model=model, protected_key=protected_key)
        target = data_dir() / "ai-settings.json"
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as file:
                temporary = Path(file.name)
                file.write(settings.model_dump_json())
            temporary.replace(target)
        except OSError as exc:
            raise ProviderError("Не удалось сохранить настройки ИИ-модели.") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return settings


def find_codex() -> str | None:
    executable = shutil.which("codex")
    if executable:
        return executable
    candidates = [Path.home() / ".local" / "bin" / "codex"]
    if os.environ.get("APPDATA"):
        candidates.append(Path(os.environ["APPDATA"]) / "npm" / "codex.cmd")
    return next((str(path) for path in candidates if path.is_file()), None)


def public_settings(settings: AISettings) -> dict:
    claude_status = claude.status() if settings.provider == "claude" else None
    available = {
        "claude": claude_status["installed"] if claude_status else claude.find_exe() is not None,
        "codex": find_codex() is not None,
        "api": bool(settings.base_url and settings.model
                    and (settings.protected_key or urlsplit(settings.base_url).hostname in LOOPBACK_HOSTS)),
    }
    return {"provider": settings.provider, "base_url": settings.base_url, "model": settings.model,
            "has_api_key": bool(settings.protected_key), "available": available,
            "ready": available[settings.provider], "claude": claude_status}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _api_completion(settings: AISettings, system: str, prompt: str, timeout: int) -> str:
    url = parse_endpoint(settings.base_url)
    endpoint = settings.base_url if url.path.endswith("/chat/completions") else settings.base_url + "/chat/completions"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if settings.protected_key:
        try:
            key = _protect_key(base64.b64decode(settings.protected_key, validate=True), decrypt=True).decode("utf-8")
        except ValueError as exc:
            raise ProviderError("Не удалось прочитать ключ. Введите его заново в настройках.") from exc
        headers["Authorization"] = f"Bearer {key}"
    payload = {"model": settings.model, "messages": [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]}
    request = Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            result = json.loads(response.read(2_000_000))
    except HTTPError as exc:
        if exc.code in (401, 403):
            raise ProviderError("Провайдер отклонил API-ключ или доступ к модели.") from exc
        if exc.code == 429:
            raise ProviderError("Провайдер ограничил частоту запросов или исчерпал квоту.") from exc
        raise ProviderError(f"Провайдер вернул HTTP {exc.code}. Проверьте адрес API и модель.") from exc
    except (URLError, OSError) as exc:
        raise ProviderError("Не удалось получить ответ от API провайдера.") from exc
    except (ValueError, UnicodeError) as exc:
        raise ProviderError("Провайдер вернул ответ в неподдерживаемом формате.") from exc
    try:
        message = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        message = None
    if not isinstance(message, str) or not message.strip():
        raise ProviderError("Провайдер не вернул текстовый ответ.")
    return message


def _codex_completion(system: str, prompt: str, timeout: int) -> str:
    executable = find_codex()
    if not executable:
        raise ProviderError("Codex CLI не найден.")
    with tempfile.TemporaryDirectory(prefix="syllabus-codex-") as workdir:
        output = Path(workdir) / "answer.txt"
        args = [executable, "--ask-for-approval", "never", "--disable", "shell_tool", "--disable", "apps",
                "--disable", "plugins", "--disable", "view_image", "--disable", "multi_agent_v2",
                "-c", 'web_search="disabled"', "-c", "mcp_servers={}", "exec", "--skip-git-repo-check",
                "--ignore-user-config", "--ignore-rules", "--ephemeral", "--sandbox", "read-only",
                "--output-last-message", str(output), "-"]
        try:
            # Do not borrow an API key from the platform's process or send it to the CLI.
            env = {name: value for name, value in os.environ.items() if name not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
            proc = subprocess.run(args, cwd=workdir, env=env, input=f"{system}\n\n{prompt}", encoding="utf-8",
                                  errors="replace", capture_output=True, timeout=timeout, creationflags=claude.NO_WINDOW)
            if proc.returncode or not output.is_file():
                raise ProviderError("Codex не ответил. Проверьте вход командой codex login status.")
            return output.read_text(encoding="utf-8")
        except subprocess.TimeoutExpired as exc:
            raise ProviderError("Codex не ответил вовремя.") from exc
        except OSError as exc:
            raise ProviderError("Не удалось запустить Codex CLI.") from exc


def complete(settings: AISettings, system: str, prompt: str, timeout: int) -> str:
    if settings.provider == "codex":
        return _codex_completion(system, prompt, timeout)
    if settings.provider == "api":
        if not settings.base_url or not settings.model:
            raise ProviderError("Укажите адрес API и модель в настройках.")
        if not settings.protected_key and urlsplit(settings.base_url).hostname not in LOOPBACK_HOSTS:
            raise ProviderError("В настройках отсутствует API-ключ выбранного провайдера.")
        return _api_completion(settings, system, prompt, timeout)
    raise ValueError("Для Claude используется собственный формат ответа.")
