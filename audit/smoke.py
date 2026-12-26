#!/usr/bin/env python3
"""冒烟测试：验证 providers.resolve + call_model 对 coding-plan 真实可用。"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / "audit"))
import providers

for ref in ["coding-plan/deepseek-v4-1-flash-261214", "coding-plan/qwen3-32b-20250429"]:
    try:
        base, key, model, prov = providers.resolve(ref)
        print(f"RESOLVE {ref} -> provider={prov} model={model} base={base}")
        print(f"  key={key[:6]}...{key[-4:]} (len={len(key)})")
    except providers.ProviderError as exc:
        print(f"RESOLVE FAIL {ref}: {exc}")

base, key, model, prov = providers.resolve("coding-plan/deepseek-v4-1-flash-261214")
print("\nCALL smoke (回复两个字):")
try:
    r = providers.call_model(base, key, model, "只回复两个字：正常", timeout=60)
    print("RESP:", repr(r[:200]))
except providers.ProviderError as exc:
    print("CALL FAIL:", str(exc)[:500])
