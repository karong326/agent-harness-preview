"""Small in-memory revocation store for API tests without production Redis."""


class RevocationStore:
    def __init__(self):
        self.revoked = set()

    async def is_token_revoked(self, token):
        return token in self.revoked

    async def revoke_token(self, token, _ttl_seconds):
        self.revoked.add(token)
