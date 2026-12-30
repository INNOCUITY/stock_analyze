"""Small provider adapters. All network use is explicit. No SDK or redirects."""

import http.client as http
import ipaddress
import json
import re
import os
import time
from urllib.parse import urlsplit


class ModelError(Exception):
    pass


def strict_json(text):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def reject(_):
        raise ValueError("invalid JSON number")

    return json.loads(text, object_pairs_hook=unique, parse_constant=reject)


def model_json(text):
    # Only a single whole-response Markdown block is tolerated; stray prose is still rejected.
    body = text.strip().lstrip("\ufeff")
    block = re.fullmatch(r"`{3}(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*`{3}", body, re.I | re.S)
    return strict_json(block.group(1) if block else body)


class Client:
    def __init__(self, allow_remote=False, env=None):
        cfg = os.environ if env is None else env
        self.style = cfg.get("FIN_API_STYLE", "openai")
        self.model = cfg.get("FIN_MODEL", "").strip()
        self.key = cfg.get("FIN_API_KEY", "").strip()
        self.attempts = self.input_tokens = self.output_tokens = self.unknown_usage = 0
        if self.style not in ("openai", "anthropic") or not self.model:
            raise ValueError("请检查 FIN_API_STYLE、FIN_MODEL")
        self.timeout = int(cfg.get("FIN_TIMEOUT", "45"))
        self.retries = int(cfg.get("FIN_RETRIES", "1"))
        self.usage_received = False
        self.billing_details = {}
        self.reasoning_effort = cfg.get("FIN_REASONING_EFFORT")
        if self.reasoning_effort not in (None,"low","high","max"):
            raise ValueError("无效的推理强度")
        self.proxy = None
        if cfg.get("FIN_ENV_PROXY") is True:
            from urllib.request import getproxies_environment
            self.proxy = getproxies_environment().get("https")
        self.json_mode = cfg.get("FIN_JSON_MODE") is True
        self.thinking = cfg.get("FIN_THINKING")
        if self.thinking not in (None, "enabled", "disabled"):
            raise ValueError("无效的思考模式")
        self.max_tokens = int(cfg.get("FIN_MAX_TOKENS", "1200"))
        self.token_field = cfg.get("FIN_TOKEN_FIELD", "max_tokens")
        if (
            not 1 <= self.timeout <= 300
            or not 0 <= self.retries <= 3
            or not 64 <= self.max_tokens <= 16384
            or self.token_field not in ("max_tokens", "max_completion_tokens")
        ):
            raise ValueError("模型请求参数超出范围")
        raw = cfg.get("FIN_BASE_URL", "").strip()
        url = urlsplit(raw)
        if (
            not url.hostname
            or url.username is not None
            or url.password is not None
            or url.scheme not in ("https", "http")
            or url.query
            or url.fragment
            or any(c in raw for c in ("\\", "\r", "\n", "\t", " "))
        ):
            raise ValueError("FIN_BASE_URL 必须是不含凭据、参数和片段的 API 根地址")
        self.host, self.port, self.scheme = url.hostname, url.port, url.scheme
        try:
            local = ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            local = self.host == "localhost"
        self.remote = not local
        if self.remote and (not allow_remote or self.scheme != "https" or not self.key):
            raise ValueError("外部服务需要 HTTPS、FIN_API_KEY 和 --allow-remote")
        suffix = "/chat/completions" if self.style == "openai" else "/messages"
        prefix = url.path.rstrip("/")
        if prefix.endswith(("/messages", "/chat/completions")):
            raise ValueError("FIN_BASE_URL 请填 API 根地址，例如 https://example.org/v1")
        self.path = prefix + suffix

    def stats(self):
        return dict(
            requests=self.attempts,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            unknown_usage=self.unknown_usage,
        )

    def _body(self, system, packet):
        user = {
            "role": "user",
            "content": json.dumps(packet, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
        }
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        body = {"model": self.model, "messages": [user]}
        if self.style == "openai":
            if self.key:
                headers["Authorization"] = "Bearer " + self.key
            body["messages"].insert(0, {"role": "system", "content": system})
            body[self.token_field] = self.max_tokens
            if self.reasoning_effort:
                body["reasoning_effort"] = self.reasoning_effort
            if self.json_mode:
                body["response_format"] = {"type": "json_object"}
            if self.thinking:
                body["thinking"] = {"type": self.thinking}
        else:
            headers["anthropic-version"] = "2023-06-01"
            if self.key:
                headers["x-api-key"] = self.key
            body.update(system=system, max_tokens=self.max_tokens)
        return headers, json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")

    def complete(self, system, packet):
        headers, body = self._body(system, packet)
        if len(body) > 180000:
            raise ModelError("input_too_large")
        ctor = http.HTTPSConnection if self.scheme == "https" else http.HTTPConnection
        for i in range(self.retries + 1):
            if self.remote and self.proxy:
                proxy = urlsplit(self.proxy)
                if (proxy.scheme != "http" or not proxy.hostname or proxy.username is not None
                        or proxy.path not in ("", "/") or proxy.query or proxy.fragment):
                    raise ModelError("unsupported_https_proxy")
                conn = ctor(proxy.hostname, port=proxy.port or 80, timeout=self.timeout)
                conn.set_tunnel(self.host, self.port or 443)
            else:
                conn = ctor(self.host, port=self.port, timeout=self.timeout)
            self.attempts += 1
            try:
                conn.request("POST", self.path, body, headers)
                res = conn.getresponse()
                if res.status == 200:
                    raw = res.read(1000001)
                    break
                self.unknown_usage += 1
                if res.status not in (429, 500, 502, 503, 504) or i == self.retries:
                    raise ModelError("http_%d" % res.status)
            except (OSError, http.HTTPException, ValueError):
                # No automatic retry when it is unknown whether a request was billed.
                self.unknown_usage += 1
                raise ModelError("transport_error") from None
            finally:
                conn.close()
            time.sleep(2**i)
        if len(raw) > 1000000:
            self.unknown_usage += 1
            raise ModelError("response_too_large")
        try:
            data = strict_json(raw)
            usage = data.get("usage") or {}
            a = usage.get("prompt_tokens", usage.get("input_tokens"))
            b = usage.get("completion_tokens", usage.get("output_tokens"))
            if type(a) is int and type(b) is int and min(a, b) >= 0:
                self.usage_received = True
                detail = usage.get("prompt_tokens_details")
                detail = detail if isinstance(detail, dict) else {}
                cached = usage.get("prompt_cache_hit_tokens", detail.get("cached_tokens",usage.get("cached_tokens")))
                if type(cached) is int and 0 <= cached <= a:
                    self.billing_details["cache_hit_tokens"] = cached
                written = detail.get("cache_write_tokens")
                if type(written) is int and 0 <= written <= a:
                    self.billing_details["cache_write_tokens"] = written
                self.input_tokens += a
                self.output_tokens += b
            else:
                self.unknown_usage += 1
            if self.style == "openai":
                choice = data["choices"][0]
                if choice.get("finish_reason") not in (None, "stop"):
                    raise ModelError("unfinished")
                text = choice["message"]["content"]
            else:
                if data.get("stop_reason") not in (None, "end_turn", "stop_sequence"):
                    raise ModelError("unfinished")
                text = "".join(x["text"] for x in data["content"] if x["type"] == "text")
            if not isinstance(text, str) or (self.key and len(self.key) > 5 and self.key in text):
                raise ModelError("rejected_response")
            return model_json(text)
        except (KeyError, ValueError, TypeError, AttributeError, IndexError, RecursionError):
            raise ModelError("invalid_response") from None
