"""在 Redis 中持久化短期认证挑战，并原子消费。

认证服务通过此适配器处理图形验证码答案、一次性人机验证令牌、邮箱验证码和冷却期。Redis 负责过期与原子验证；路由不构造键，PostgreSQL 仓储也不保存这些值。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from captcha.image import ImageCaptcha


class RedisAuthStore:
    CHALLENGE_TTL = 300
    HUMAN_TTL = 300
    EMAIL_CODE_TTL = 120
    EMAIL_COOLDOWN_TTL = 60
    EMAIL_CODE_MAX_FAILURES = 5
    # 答错时保留邮箱验证码直至过期，只有正确答案才会移除它。
    # Lua 保证并发登录请求中的这一决策具有原子性。
    VERIFY_EMAIL_CODE = """
local expected = redis.call('GET', KEYS[1])
if not expected then return 0 end
if expected ~= ARGV[1] then
  local failures = redis.call('INCR', KEYS[2])
  if failures == 1 then
    redis.call('PEXPIRE', KEYS[2], math.max(redis.call('PTTL', KEYS[1]), 1))
  end
  if failures >= tonumber(ARGV[2]) then
    redis.call('DEL', KEYS[1], KEYS[2])
    return 3
  end
  return 1
end
redis.call('DEL', KEYS[1], KEYS[2])
return 2
"""

    def __init__(self, client, *, namespace: str = "agent_harness:auth"):
        self.client = client
        self.namespace = namespace.rstrip(":")

    def key(self, category: str, identifier: str) -> str:
        return f"{self.namespace}:{category}:{identifier}"

    @staticmethod
    def email_id(email: str) -> str:
        return hashlib.sha256(email.strip().lower().encode()).hexdigest()

    async def create_human_challenge(self) -> dict[str, str]:
        answer = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(5))
        challenge_id = secrets.token_urlsafe(18)
        image = ImageCaptcha(width=180, height=70).generate(answer).getvalue()
        await self.client.setex(self.key("human_challenge", challenge_id), self.CHALLENGE_TTL, answer)
        return {"challenge_id": challenge_id,
                "image_data_url": "data:image/png;base64," + base64.b64encode(image).decode("ascii")}

    async def verify_human_challenge(self, challenge_id: str, answer: str) -> str | None:
        expected = await self.client.getdel(self.key("human_challenge", challenge_id))
        if not isinstance(expected, str) or not hmac.compare_digest(expected, answer.strip().upper()):
            return None
        token = secrets.token_urlsafe(18)
        await self.client.setex(self.key("human_verified", token), self.HUMAN_TTL, "verified")
        return token

    async def consume_human_token(self, token: str) -> bool:
        return await self.client.getdel(self.key("human_verified", token)) == "verified"

    async def start_email_cooldown(self, email: str) -> bool:
        result = await self.client.set(self.key("email_cooldown", self.email_id(email)), "cooling",
                                       ex=self.EMAIL_COOLDOWN_TTL, nx=True)
        return bool(result)

    async def clear_email_cooldown(self, email: str) -> None:
        await self.client.delete(self.key("email_cooldown", self.email_id(email)))

    async def save_email_code(self, email: str, code: str) -> None:
        await self.client.delete(self.key("email_failures", self.email_id(email)))
        await self.client.setex(self.key("email_code", self.email_id(email)), self.EMAIL_CODE_TTL, code)

    async def get_email_code(self, email: str) -> str | None:
        return await self.client.get(self.key("email_code", self.email_id(email)))

    async def verify_email_code(self, email: str, code: str) -> int:
        '不存在返回 0，答案错误返回 1，已消费返回 2，尝试次数耗尽返回 3。'
        return int(await self.client.eval(
            self.VERIFY_EMAIL_CODE, 2,
            self.key("email_code", self.email_id(email)),
            self.key("email_failures", self.email_id(email)),
            code, self.EMAIL_CODE_MAX_FAILURES))

    async def delete_email_code(self, email: str) -> None:
        await self.client.delete(self.key("email_code", self.email_id(email)),
                                 self.key("email_failures", self.email_id(email)))

    def revoked_key(self, token: str) -> str:
        return self.key("revoked_jwt", hashlib.sha256(token.encode()).hexdigest())

    async def revoke_token(self, token: str, ttl_seconds: int) -> None:
        await self.client.setex(self.revoked_key(token), ttl_seconds, "revoked")

    async def is_token_revoked(self, token: str) -> bool:
        return await self.client.get(self.revoked_key(token)) == "revoked"

    async def ping(self) -> bool:
        return bool(await self.client.ping())

    async def close(self) -> None:
        await self.client.aclose()
