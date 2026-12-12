"""HTTP transport for the local llama-server OpenAI-compatible API."""

from __future__ import annotations

import base64
import http.client
import io
import json
import socket
import time
import urllib.error
import urllib.parse

from PIL import Image, ImageOps


def _close_connection(conn):
    sock = getattr(conn, "sock", None)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    try:
        conn.close()
    except Exception:
        pass


def _open_chat_request(runtime, payload, headers, cancel=None):
    runtime._iptal_kontrolu(cancel)
    parsed = urllib.parse.urlsplit(runtime.ADRES)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    base_path = parsed.path.rstrip("/")
    path = f"{base_path}/v1/chat/completions"
    conn_cls = (http.client.HTTPSConnection if parsed.scheme == "https"
                else http.client.HTTPConnection)
    conn = conn_cls(host, port, timeout=runtime.ISTEK_SURE)
    close_fn = lambda: _close_connection(conn)
    register = getattr(runtime, "_register_cancel_closer", None)
    unregister = getattr(runtime, "_unregister_cancel_closer", None)
    if register is not None:
        register(cancel, close_fn)
    try:
        runtime._iptal_kontrolu(cancel)
        data = json.dumps(payload).encode("utf-8")
        conn.request("POST", path, body=data, headers=headers)
        runtime._iptal_kontrolu(cancel)
        response = conn.getresponse()
        if response.status >= 400:
            raw = response.read()
            try:
                detail = json.loads(raw.decode("utf-8"))
                message = (detail.get("error") or {}).get("message") or f"HTTP {response.status}"
            except Exception:
                message = f"HTTP {response.status}"
            raise runtime.LLMHatasi("llama-server hatası: " + str(message)[:200],
                                    "model")
        sock = getattr(conn, "sock", None) or getattr(
            getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
        if sock is not None:
            sock.settimeout(0.5)
        return conn, response, close_fn
    except Exception:
        if unregister is not None:
            unregister(close_fn)
        _close_connection(conn)
        raise


def request_json(runtime, payload, cancel=None):
    conn = None
    close_fn = None
    unregister = getattr(runtime, "_unregister_cancel_closer", None)
    try:
        conn, response, close_fn = _open_chat_request(
            runtime, payload,
            {"Content-Type": "application/json", "Connection": "close"},
            cancel=cancel,
        )
        chunks = []
        while True:
            runtime._iptal_kontrolu(cancel)
            try:
                chunk = (response.read1(65536) if hasattr(response, "read1")
                         else response.read(65536))
            except socket.timeout:
                continue
            if not chunk:
                break
            chunks.append(chunk)
        result = json.loads(b"".join(chunks).decode("utf-8"))
    except runtime.LLMHatasi:
        raise
    except (http.client.HTTPException, urllib.error.URLError, OSError) as exc:
        if cancel is not None and cancel.is_set():
            raise runtime.LLMHatasi("İş durduruldu", "iptal") from exc
        reason = getattr(exc, "reason", exc)
        raise runtime.LLMHatasi("llama-server erişilemiyor: %s" % reason,
                                "surec") from exc
    finally:
        if unregister is not None and close_fn is not None:
            unregister(close_fn)
        if conn is not None:
            _close_connection(conn)
    try:
        choice = result["choices"][0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        reasoning = message.get("reasoning_content") or ""
    except (KeyError, IndexError, TypeError):
        raise runtime.LLMHatasi("yanıt beklenen biçimde değil", "model") from None
    timings = result.get("timings") or {}
    usage = result.get("usage") or {}
    token = timings.get("predicted_n") or usage.get("completion_tokens")
    if token is None:
        token = max(1, round(len(content) / 4))
    return content, {
        "token": int(token),
        "tok_s": timings.get("predicted_per_second"),
        "prompt_token": timings.get("prompt_n") or usage.get("prompt_tokens"),
        "finish": choice.get("finish_reason"),
        "model": result.get("model"),
        "reasoning_content": reasoning,
    }


def parse_stream_line(line):
    if not isinstance(line, str) or not line.startswith("data:"):
        return None
    value = line[5:].strip()
    if value == "[DONE]":
        return "__DONE__"
    try:
        return json.loads(value)
    except Exception:
        return None


def request_stream(runtime, payload, text_callback=None, reasoning_callback=None,
                   retry=0, cancel=None):
    stream_payload = dict(payload)
    stream_payload["stream"] = True
    conn = None
    close_fn = None
    unregister = getattr(runtime, "_unregister_cancel_closer", None)
    try:
        conn, response, close_fn = _open_chat_request(
            runtime, stream_payload,
            {"Content-Type": "application/json",
             "Accept": "text/event-stream", "Connection": "close"},
            cancel=cancel,
        )
        content = ""
        reasoning = ""
        final = {}
        while True:
            runtime._iptal_kontrolu(cancel)
            try:
                line = response.readline()
            except socket.timeout:
                continue
            if not line:
                break
            chunk = parse_stream_line(line.decode("utf-8", "replace").strip())
            if chunk is None or chunk == "__DONE__" or not isinstance(chunk, dict):
                continue
            choices = chunk.get("choices") or []
            if not isinstance(choices, list) or not choices:
                continue
            choice = choices[0]
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                delta = {}
            text = delta.get("content") or ""
            if text:
                content += text
                if text_callback:
                    text_callback(text)
            reason = delta.get("reasoning_content") or ""
            if reason:
                reasoning += reason
                if reasoning_callback:
                    reasoning_callback(reason)
            if choice.get("finish_reason"):
                final["finish"] = choice.get("finish_reason")
            timings = chunk.get("timings") or {}
            usage = chunk.get("usage") or {}
            if timings or usage:
                final["timings"] = timings
                final["usage"] = usage
            if chunk.get("model"):
                final["model"] = chunk.get("model")
    except runtime.LLMHatasi:
        raise
    except (http.client.HTTPException, urllib.error.URLError, ConnectionResetError,
            ConnectionAbortedError, BrokenPipeError, OSError) as exc:
        if cancel is not None and cancel.is_set():
            raise runtime.LLMHatasi("İş durduruldu", "iptal") from exc
        if retry < 2:
            if cancel is not None:
                if cancel.wait(0.5):
                    raise runtime.LLMHatasi("İş durduruldu", "iptal") from exc
            else:
                time.sleep(0.5)
            return request_stream(runtime, payload, text_callback=text_callback,
                                  reasoning_callback=reasoning_callback,
                                  retry=retry + 1, cancel=cancel)
        raise runtime.LLMHatasi("llama-server bağlantısı sıfırlandı: %s"
                                % str(exc)[:200], "surec") from exc
    finally:
        if unregister is not None and close_fn is not None:
            unregister(close_fn)
        if conn is not None:
            _close_connection(conn)
    timings = final.get("timings") or {}
    usage = final.get("usage") or {}
    token = timings.get("predicted_n") or usage.get("completion_tokens")
    if token is None:
        token = max(1, round(len(content) / 4))
    return content, {
        "token": int(token),
        "tok_s": timings.get("predicted_per_second"),
        "prompt_token": timings.get("prompt_n") or usage.get("prompt_tokens"),
        "finish": final.get("finish"),
        "model": final.get("model"),
        "reasoning_content": reasoning,
    }


def image_data_url(runtime, image):
    if not isinstance(image, dict):
        raise runtime.LLMHatasi("görsel girdisi bozuk", "istek")
    if image.get("url") or image.get("path") or image.get("href"):
        raise runtime.LLMHatasi("görsel yalnızca base64 kabul edilir", "istek")
    if image.get("mime") not in ("image/jpeg", "image/png", "image/webp"):
        raise runtime.LLMHatasi("desteklenmeyen görsel türü", "istek")
    data = image.get("veri")
    if not isinstance(data, str) or len(data) > 30 * 1024 * 1024:
        raise runtime.LLMHatasi("görsel verisi yok veya çok büyük", "istek")
    try:
        raw = base64.b64decode(data, validate=True)
    except Exception:
        raise runtime.LLMHatasi("görsel base64 bozuk", "istek") from None
    if len(raw) > runtime.GORSEL_HAM_SINIR:
        raise runtime.LLMHatasi("görsel çok büyük", "istek")
    try:
        picture = Image.open(io.BytesIO(raw))
        picture = ImageOps.exif_transpose(picture).convert("RGB")
        if max(picture.size) > runtime.GORSEL_UZUN_KENAR:
            scale = runtime.GORSEL_UZUN_KENAR / max(picture.size)
            picture = picture.resize(
                (max(1, round(picture.size[0] * scale)),
                 max(1, round(picture.size[1] * scale))), Image.LANCZOS)
        output = io.BytesIO()
        picture.save(output, format="JPEG", quality=85)
    except Exception:
        raise runtime.LLMHatasi("görsel okunamadı", "istek") from None
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")
