import html
import math
import os
from typing import Any, Callable, Dict, List, Optional
import requests


StrategyFunc = Callable[
    [str, List[list], str, Optional[List[list]], str, Dict[str, Any]],
    Optional[Dict[str, Any]],
]
AlertSenderFunc = Callable[[List[Dict[str, Any]], Dict[str, Any]], None]

STRATEGY_REGISTRY: Dict[str, StrategyFunc] = {}
ALERT_REGISTRY: Dict[str, AlertSenderFunc] = {}


def register_strategy(name: str) -> Callable[[StrategyFunc], StrategyFunc]:
    def decorator(func: StrategyFunc) -> StrategyFunc:
        STRATEGY_REGISTRY[name] = func
        return func
    return decorator


def register_alert(name: str) -> Callable[[AlertSenderFunc], AlertSenderFunc]:
    def decorator(func: AlertSenderFunc) -> AlertSenderFunc:
        ALERT_REGISTRY[name] = func
        return func
    return decorator


def get_strategy(name: str) -> StrategyFunc:
    if name not in STRATEGY_REGISTRY:
        raise KeyError(f"Unknown strategy: {name}")
    return STRATEGY_REGISTRY[name]


def get_alert(name: str) -> AlertSenderFunc:
    if name not in ALERT_REGISTRY:
        raise KeyError(f"Unknown alert sender: {name}")
    return ALERT_REGISTRY[name]


def resolve_telegram_credentials(
    cfg: Optional[Dict[str, Any]] = None,
    bot_token_env: str = "TELEGRAM_BOT_TOKEN",
    chat_id_env: str = "TELEGRAM_CHAT_ID",
) -> tuple[str, str]:
    cfg = cfg or {}
    token_env = cfg.get("bot_token_env", bot_token_env)
    chat_env = cfg.get("chat_id_env", chat_id_env)

    # Secrets are intentionally environment-only; never store credentials in config.
    bot_token = os.getenv(token_env, "").strip()
    chat_id = os.getenv(chat_env, "").strip()
    return bot_token, chat_id


def send_telegram_text(
    text: str,
    bot_token_env: str = "TELEGRAM_BOT_TOKEN",
    chat_id_env: str = "TELEGRAM_CHAT_ID",
    cfg: Optional[Dict[str, Any]] = None,
) -> None:
    bot_token, chat_id = resolve_telegram_credentials(
        cfg=cfg,
        bot_token_env=bot_token_env,
        chat_id_env=chat_id_env,
    )
    if not bot_token or not chat_id or not text:
        return

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    for i in range(0, len(text), 3800):
        part = text[i : i + 3800]
        resp = requests.post(
            url,
            json={
                "chat_id": chat_id,
                "text": part,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        resp.raise_for_status()


def compute_ema(values: List[float], period: int) -> List[float]:
    if len(values) < period or period <= 0:
        return []
    alpha = 2.0 / (period + 1.0)
    seed = sum(values[:period]) / float(period)
    emas = [seed]
    for price in values[period:]:
        emas.append((price - emas[-1]) * alpha + emas[-1])
