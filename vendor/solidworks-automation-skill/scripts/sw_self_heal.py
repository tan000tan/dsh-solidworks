"""v0.6.0 阶段 4：几何奖励断言与 3 轮自动回滚自愈闭环。"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional


class SelfHealingCadLoop:
    """最多 3 轮的几何奖励断言 + 自动回滚自愈闭环。"""

    def __init__(self, max_rounds: int = 3) -> None:
        self.max_rounds = max_rounds

    def run_with_healing(
        self,
        initial_params: Dict[str, Any],
        execute_fn: Callable[[Dict[str, Any]], Dict[str, Any]],
        rollback_fn: Callable[[], None],
        adjust_fn: Callable[[Dict[str, Any], int, str], Dict[str, Any]],
    ) -> Dict[str, Any]:
        params = dict(initial_params)
        history: List[Dict[str, Any]] = []

        for round_idx in range(1, self.max_rounds + 1):
            res = execute_fn(params)
            vol = float(res.get("volume_mm3", 0.0) or 0.0)
            ok = bool(res.get("ok")) and vol > 0.0
            history.append({"round": round_idx, "params": dict(params), "ok": ok, "volume_mm3": vol})
            if ok:
                return {"status": "healed" if round_idx > 1 else "ok", "rounds": round_idx, "result": res, "history": history}

            rollback_fn()
            err_msg = str(res.get("error", "geometry_invalid"))
            params = adjust_fn(params, round_idx, err_msg)

        return {"status": "failed", "rounds": self.max_rounds, "history": history}
