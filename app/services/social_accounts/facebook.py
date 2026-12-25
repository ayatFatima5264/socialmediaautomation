"""Facebook OAuth provider (Meta Login)."""
from __future__ import annotations

from app.config import settings
from app.schemas.post import Platform
from app.services.social import meta_graph
from app.services.social_accounts.base import (
    OAuthError,
    OAuthProvider,
    OAuthTokens,
    ProfileInfo,
)


class FacebookProvider(OAuthProvider):
    platform = Platform.facebook
    slug = "facebook"

    scopes = ["public_profile", "email", "pages_show_list", "pages_manage_posts"]
    # Publishing to a Page needs both Page discovery and Page posting permission.
    required_scopes = ["pages_show_list", "pages_manage_posts"]
    scope_separator = ","
    token_auth = "body"
    # Force a fresh Facebook login + account selection on every connect.
    authorize_params = {"auth_type": "reauthenticate"}
    # Meta renews the long-lived user token itself via `fb_exchange_token`;
    # there is no separate refresh token.
    refresh_uses_access_token = True

    # Facebook & Instagram share the single Meta app's credentials.
    @property
    def client_id(self) -> str | None:  # type: ignore[override]
        return settings.meta_app_id

    @property
    def client_secret(self) -> str | None:  # type: ignore[override]
        return settings.meta_app_secret

    @property
    def redirect_uri(self) -> str:  # type: ignore[override]
        return settings.meta_redirect_uri or settings.callback_url("facebook")

    @property
    def authorize_endpoint(self) -> str:  # type: ignore[override]
        return f"https://www.facebook.com/{settings.meta_graph_version}/dialog/oauth"

    @property
    def token_endpoint(self) -> str:  # type: ignore[override]
        return f"https://graph.facebook.com/{settings.meta_graph_version}/oauth/access_token"

    async def exchange_code(
        self, code: str, *, code_verifier: str | None = None
    ) -> OAuthTokens:
        if not (settings.meta_app_id and settings.meta_app_secret):
            raise OAuthError(
                "facebook: META_APP_ID and META_APP_SECRET are required to "
                "exchange or renew tokens."
            )
        short = await super().exchange_code(code, code_verifier=code_verifier)
        upgraded = await self._upgrade_token(short.access_token, raw=short.raw)
        if not upgraded.raw.get("scope"):
            granted = await meta_graph.granted_permissions(upgraded.access_token)
            if granted:
                upgraded.raw["scope"] = granted
        return upgraded

    async def refresh(self, refresh_token: str) -> OAuthTokens:
        """Renew a long-lived token. Takes the *access* token: Facebook's
        `fb_exchange_token` grant returns a fresh ~60-day user token."""
        return await self._upgrade_token(refresh_token, raw={})

    async def _upgrade_token(self, access_token: str, *, raw: dict) -> OAuthTokens:
        if not (settings.meta_app_id and settings.meta_app_secret):
            raise OAuthError(
                "facebook: META_APP_ID and META_APP_SECRET are required to "
                "exchange or renew tokens."
            )
        try:
            long_token, expires_in = await meta_graph.exchange_for_long_lived_token(
                access_token
            )
        except meta_graph.GraphAPIError as exc:
            raise OAuthError(f"facebook: {exc}") from exc
        if not long_token:
            raise OAuthError("facebook: token exchange returned no access token.")
        return OAuthTokens(
            access_token=long_token, expires_in=expires_in, raw=raw
        )

    async def fetch_profile(self, tokens: OAuthTokens) -> ProfileInfo:
        base = f"https://graph.facebook.com/{settings.meta_graph_version}"
        data = await self._get_json(
            f"{base}/me",
            token=tokens.access_token,
            params={"fields": "id,name,picture.type(large)"},
            bearer=False,
        )
        picture = (data.get("picture") or {}).get("data", {}).get("url")
        account_id = str(data.get("id", ""))
        return ProfileInfo(
            account_id=account_id,
            username=data.get("name"),
            display_name=data.get("name"),
            profile_picture=picture,
            # For Facebook the publishing target and the login id are the same
            # app-scoped user id. Recorded under both names so Meta's
            # data-deletion callback can match on one column for every platform.
            platform_user_id=account_id or None,
        )
