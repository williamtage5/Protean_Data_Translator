"""Call an OpenAI-compatible API from the local translator process."""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .errors import ValidationError
from .providers import RESPONSE_SCHEMA
from .storage import json_text


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenAICompatibleProvider:
    def __init__(self, base_url, model, api_key, *, api="chat_completions", timeout=120):
        try:
            url = urlsplit(base_url)
            local_http = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
            if (not url.hostname or (url.scheme != "https" and not local_http)
                    or url.username or url.password or url.query or url.fragment):
                raise ValueError
        except ValueError:
            raise ValidationError("Set a valid HTTPS API base URL or a local HTTP endpoint") from None
        if not model or not api_key or any(character in api_key for character in "\r\n"):
            raise ValidationError("Set DATA_TRANSLATOR_MODEL and DATA_TRANSLATOR_API_KEY")
        if api not in {"chat_completions", "responses"}:
            raise ValidationError("Set DATA_TRANSLATOR_API to chat_completions or responses")
        endpoint = "chat/completions" if api == "chat_completions" else "responses"
        self.url = base_url.rstrip("/") + "/" + endpoint
        self.model = model
        self._api_key = api_key
        self.api = api
        self.timeout = timeout
        self._opener = build_opener(RejectRedirects())

    def propose(self, instructions, context):
        system = (instructions + "\nReturn only a JSON object following this schema:\n"
                  + json_text(RESPONSE_SCHEMA))
        data = json_text(context)
        if len((system + data).encode("utf-8")) > 250_000:
            raise ValidationError("Generation context is too large")
        messages = [{"role": "system", "content": system}, {"role": "user", "content": data}]
        if self.api == "chat_completions":
            payload = {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "response_format": {"type": "json_object"},
            }
        else:
            payload = {"model": self.model, "input": messages, "stream": False, "store": False}
        request = Request(self.url, data=json_text(payload).encode("utf-8"), headers={
            "Authorization": "Bearer " + self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "data-translator/0.1",
        }, method="POST")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(2_000_001)
        except HTTPError as exc:
            status = exc.code
            detail = ""
            try:
                body = exc.read(2048).decode("utf-8", errors="replace").strip()
                parsed = json.loads(body) if body else {}
                if isinstance(parsed, dict):
                    err = parsed.get("error")
                    if isinstance(err, dict) and err.get("message"):
                        detail = str(err["message"]).strip()[:200]
                    elif isinstance(err, str):
                        detail = err.strip()[:200]
            except Exception:
                detail = ""
            finally:
                exc.close()
            suffix = f" ({detail})" if detail else ""
            raise ValidationError(f"Relay API returned HTTP {status}{suffix}. Check the endpoint, model and credentials.") from None
        except (URLError, OSError, ValueError):
            raise ValidationError("Could not reach the relay API") from None
        if len(raw) > 2_000_000:
            raise ValidationError("Relay API response exceeded the size limit")
        try:
            result = json.loads(raw)
            if self.api == "chat_completions":
                content = result["choices"][0]["message"]["content"]
            else:
                content = "".join(
                    part["text"] for item in result["output"] if item.get("type") == "message"
                    for part in item["content"] if part.get("type") == "output_text"
                )
            content = content.strip()
            if content.startswith("```"):
                lines = content.splitlines()
                if lines and lines[-1].strip() == "```":
                    content = "\n".join(lines[1:-1]).strip()
            try:
                answer = json.loads(content)
            except ValueError:
                start = content.find("{")
                end = content.rfind("}")
                if start == -1 or end <= start:
                    raise
                answer = json.loads(content[start : end + 1])
            if not isinstance(answer, dict) or answer.get("status") not in {"candidate", "sample", "needs_input", "tool_call"}:
                raise ValueError
            return answer
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise ValidationError("Relay API did not return valid converter generation JSON") from None
