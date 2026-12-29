"""Foreground CLI adapters. Prompt bytes only go to stdin, never to a shell."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from urllib.parse import urlsplit

from . import quota

NAMES = ("claude", "gemini", "opencode")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_OC_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.:-]*")


def _system_proxy(env):
    """Node does not always inherit the Windows user's HTTPS proxy."""
    if os.name != "nt" or any(env.get(k) for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY")):
        return
    import urllib.request
    proxy = urllib.request.getproxies().get("https")
    if proxy:
        url = urlsplit(proxy)
        if (url.scheme in ("http", "https") and url.hostname in ("127.0.0.1", "localhost", "::1")
                and not url.username and not url.password):
            env["HTTPS_PROXY"] = proxy
            env.setdefault("NO_PROXY", "localhost,127.0.0.1,::1")


def valid(host, model):
    pattern = _OC_MODEL if host == "opencode" and model != "default" else _MODEL
    return len(model) <= 120 and bool(pattern.fullmatch(model))


def _installed(path, project):
    if not path:
        return None
    item = Path(path)
    if not item.is_absolute() or not item.is_file():
        return None
    real = item.resolve()
    for candidate in (item, real):
        if candidate.is_relative_to(project) or candidate.parent == Path.cwd().resolve():
            return None
    if os.name == "nt" and real.suffix.lower() not in (".exe", ".js", ".cjs"):
        return None
    return str(real)


def executable(host, project):
    choices = []
    if os.name == "nt":
        local, roaming = os.getenv("LOCALAPPDATA"), os.getenv("APPDATA")
        if host == "opencode" and local:
            choices.append(Path(local) / "Programs/ai.opencode.desktop/resources/opencode-cli.exe")
        choices.append(shutil.which(host + ".exe"))
        if roaming:
            npm = Path(roaming) / "npm/node_modules"
            if host == "gemini":
                node = _installed(shutil.which("node.exe"), project)
                if node:
                    for entry in ("bundle/gemini.js", "dist/index.js"):
                        script = _installed(npm / "@google/gemini-cli" / entry, project)
                        if script:
                            return (node, script)
            elif host == "claude":
                choices.append(npm / "@anthropic-ai/claude-code/bin/claude.exe")
            else:
                choices.extend((npm / "opencode-ai/node_modules").glob("opencode-windows-*/bin/opencode.exe"))
    else:
        choices.append(shutil.which(host))
    for item in choices:
        installed = _installed(item, project)
        if installed:
            return installed
    return None


def _parse(host, raw):
    if host == "opencode":
        text = []
        done = False
        for line in raw.splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            kind = event["type"]
            if kind in ("error", "tool_use", "tool_call"):
                raise ValueError("unexpected event")
            if kind == "text":
                text.append(event["part"]["text"])
            if kind == "step_finish":
                done = event["part"].get("reason") in ("stop", "end_turn")
        if not done:
            raise ValueError("incomplete event stream")
        return "".join(text)
    obj = json.loads(raw)
    if obj.get("is_error") or obj.get("error"):
        raise ValueError("client rejected the request")
    if host == "claude":
        if obj.get("subtype") != "success":
            raise ValueError("incomplete result")
        return obj["result"]
    if obj.get("stats", {}).get("tools", {}).get("totalCalls", 0):
        raise ValueError("unexpected tool use")
    return obj["response"]


def invoke(host, path, model, directory, prompt):
    from .hosts import _env, _FLAGS, _TIMEOUT
    if host not in NAMES or not valid(host, model):
        raise ValueError("unsupported CLI or model")
    env = _env()
    for key in ("ANTHROPIC_API_KEY", "OPENCODE_API_KEY",
                "NODE_OPTIONS", "NODE_PATH", "BASH_ENV", "ENV"):
        env.pop(key, None)
    if host != "claude":
        env.pop("ANTHROPIC_AUTH_TOKEN", None)
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    env.update(NO_COLOR="1", PWD=directory)
    cmd = list(path) if isinstance(path, tuple) else [path]
    if host == "claude":
        endpoint = urlsplit(env.get("ANTHROPIC_BASE_URL", ""))
        if endpoint.hostname in ("127.0.0.1", "localhost", "::1"):
            try:
                port = endpoint.port or (443 if endpoint.scheme == "https" else 80)
                with socket.create_connection((endpoint.hostname, port), timeout=1):
                    pass
            except (OSError, ValueError):
                raise quota.Unavailable("Claude Code local gateway is unavailable. Start the configured service.") from None
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        cmd += ["-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
                "--setting-sources", "", "--no-session-persistence", "--disable-slash-commands"]
    elif host == "gemini":
        _system_proxy(env)
        # The client runs in our fresh empty scratch directory, never the project.
        if "GEMINI_CLI_TRUSTED_FOLDERS_PATH" not in env:
            trusted = Path(directory) / "ledger-folders.json"
            trusted.write_text(json.dumps({str(Path(directory).resolve()): "TRUST_FOLDER"}), encoding="utf-8")
            env["GEMINI_CLI_TRUSTED_FOLDERS_PATH"] = str(trusted)
        policy = Path(directory) / "ledger-policy.toml"
        policy.write_text('[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 999\n', encoding="utf-8")
        cmd += ["--output-format", "json", "--allowed-mcp-server-names", "ledger-none",
                "--extensions", "none", "--admin-policy", str(policy),
                "--prompt", "Respond to the request on stdin. No tools. Return JSON only."]
    else:
        _system_proxy(env)
        env.update(OPENCODE_DISABLE_AUTOUPDATE="true", OPENCODE_DISABLE_PROJECT_CONFIG="true",
                   OPENCODE_DISABLE_DEFAULT_PLUGINS="true", OPENCODE_DISABLE_CLAUDE_CODE="true",
                   OPENCODE_PERMISSION='{"*":"deny"}',
                   OPENCODE_CONFIG_CONTENT='{"permission":{"*":"deny"},"share":"disabled"}')
        cmd += ["run", "--standalone", "--format", "json", "--archived"]
    if model != "default":
        cmd += ["--model", model]
    try:
        proc = subprocess.run(cmd, input=prompt + "\n", capture_output=True, cwd=directory,
                              env=env, encoding="utf-8", errors="replace", timeout=_TIMEOUT,
                              creationflags=_FLAGS)
        quota.inspect_failure(proc.stdout)
        if proc.returncode:
            quota.inspect_failure(proc.stderr)
            raise ValueError("nonzero exit")
        result = _parse(host, proc.stdout)
        if not isinstance(result, str) or not result.strip():
            raise ValueError("empty reply")
        return result, None
    except subprocess.TimeoutExpired as exc:
        for stream in (exc.stdout, exc.stderr):
            if stream:
                quota.inspect_failure(stream.decode("utf-8", "replace") if isinstance(stream, bytes) else stream)
        raise ValueError(f"{host} stopped (timeout). No automatic retry.") from None
    except quota.Exhausted:
        raise
    except (AttributeError, TypeError, KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
        reason = "incomplete response"
        if "proc" in locals():
            details = (proc.stderr + proc.stdout).lower()
            reason = next((hint for hint in ("not logged in", "403", "401", "429", "quota", "rate limit",
                                              "network", "connection", "model not found", "unauthorized",
                                              "unknown argument", "unknown option") if hint in details), reason)
        raise ValueError(f"{host} stopped ({reason}). Check login, connection, model and quota. "
                         "No automatic retry.") from None
