# -*- coding: utf-8 -*-
"""
大模型客户端（OpenAI 兼容协议）
================================
课程要求“调用 API”，本模块负责“AI 部分真的去调大模型”：
按 OpenAI 的 /chat/completions 协议发起请求，支持工具调用（function calling）、
JSON 结构化输出与错误降级。

兼容服务（改 base_url + model 即可，均走同一套协议）：
  * 火山方舟（豆包）：https://ark.cn-beijing.volces.com/api/v3 ，model 填“接入点 ID”或模型名
  * DeepSeek：https://api.deepseek.com/v1 ，model=deepseek-chat
  * Moonshot：https://api.moonshot.cn/v1 ，model=kimi-k2
  * OpenAI：https://api.openai.com/v1 ，model=gpt-4o-mini
  * 通义 / 智谱等提供 OpenAI 兼容入口的服务

配置来源（优先级从高到低）：
  1. 环境变量 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL / LLM_PROVIDER
  2. data/llm_config.json
没有 key 时 available=False，上层自动退回离线规则引擎，界面会显示当前模式。
"""
import json
import os
import time
import urllib.error
import urllib.request

from core.external import open_url, system_proxy

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, "data", "llm_config.json")

DEFAULT_CONFIG = {
    "enabled": True,
    "provider": "火山方舟（豆包）",
    "base_url": "https://ark.cn-beijing.volces.com/api/v3",
    "model": "",
    "api_key": "",
    "temperature": 0.3,
    "max_tokens": 900,
    "timeout": 45,
}


class LLMError(Exception):
    def __init__(self, message, status=0):
        super().__init__(message)
        self.message = message
        self.status = status


class LLMClient:
    def __init__(self, config_path=CONFIG_PATH, logger=None):
        self.logger = logger
        self.config = dict(DEFAULT_CONFIG)
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    self.config.update(json.load(f))
            except (OSError, ValueError):
                pass
        self.config["api_key"] = (os.environ.get("LLM_API_KEY") or self.config.get("api_key") or "").strip()
        self.config["base_url"] = (os.environ.get("LLM_BASE_URL") or self.config.get("base_url") or "").strip()
        self.config["model"] = (os.environ.get("LLM_MODEL") or self.config.get("model") or "").strip()
        self.config["provider"] = (os.environ.get("LLM_PROVIDER") or self.config.get("provider") or "").strip()

    # ------------------------------ 状态 ------------------------------ #
    @property
    def available(self):
        return bool(self.config.get("enabled") and self.config.get("api_key")
                    and self.config.get("model") and self.config.get("base_url"))

    def status(self):
        key = self.config.get("api_key") or ""
        masked = (key[:6] + "…" + key[-4:]) if len(key) > 12 else ("已配置" if key else "")
        reason = ""
        if not self.config.get("enabled"):
            reason = "配置中已关闭大模型"
        elif not key:
            reason = "未配置 api_key（可在 data/llm_config.json 或环境变量 LLM_API_KEY 中填写）"
        elif not self.config.get("model"):
            reason = "未配置 model（火山方舟填接入点 ID）"
        return {
            "enabled": self.available,
            "mode": "llm" if self.available else "offline",
            "provider": self.config.get("provider"),
            "model": self.config.get("model"),
            "base_url": self.config.get("base_url"),
            "key": masked,
            "reason": reason,
        }

    # ------------------------------ 请求 ------------------------------ #
    def chat(self, messages, tools=None, temperature=None, max_tokens=None,
             response_format=None, timeout=None):
        if not self.available:
            raise LLMError("大模型未配置，无法调用")
        url = self.config["base_url"].rstrip("/") + "/chat/completions"
        payload = {
            "model": self.config["model"],
            "messages": messages,
            "temperature": self.config.get("temperature", 0.3) if temperature is None else temperature,
            "max_tokens": max_tokens or self.config.get("max_tokens", 900),
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if response_format:
            payload["response_format"] = response_format

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + self.config["api_key"],
            "Accept": "application/json",
            "User-Agent": "GeoAccessAI/1.0",
        })

        started = time.time()
        try:
            with open_url(req, timeout or self.config.get("timeout", 45)) as resp:
                status = resp.status
                raw = resp.read()
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "ignore")[:300]
            except OSError:
                pass
            ms = int((time.time() - started) * 1000)
            self._log(url, e.code, ms, 0, state="error")
            raise LLMError("大模型返回 HTTP %d：%s" % (e.code, detail or "请求被拒绝"), e.code)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            ms = int((time.time() - started) * 1000)
            self._log(url, 0, ms, 0, state="error")
            raise LLMError("无法连接大模型服务（%s），已自动切换离线引擎" % str(getattr(e, "reason", e))[:80])

        ms = int((time.time() - started) * 1000)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._log(url, status, ms, len(raw), state="bad-json")
            raise LLMError("大模型返回内容无法解析")

        if "error" in data:
            self._log(url, status, ms, len(raw), state="error")
            raise LLMError("大模型返回错误：%s" % str(data["error"])[:160])

        usage = data.get("usage", {}) or {}
        self._log(url, status, ms, len(raw), usage=usage)
        choice = (data.get("choices") or [{}])[0]
        return {
            "message": choice.get("message", {}),
            "finish_reason": choice.get("finish_reason"),
            "usage": usage,
            "ms": ms,
            "model": data.get("model", self.config["model"]),
        }

    def _log(self, url, status, ms, size, usage=None, state=""):
        if not self.logger:
            return
        extra = {"model": self.config.get("model"), "state": state or "ok"}
        if usage:
            extra["tokens"] = usage.get("total_tokens")
        self.logger.record_call("大模型 Chat Completions", url, status, ms, size, extra=extra)
