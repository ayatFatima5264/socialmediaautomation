"""LinkedIn OAuth provider (OpenID Connect + posting).

Connected account represents the authenticated LinkedIn member (personal identity).
Company Page destinations are discovered separately from organization ACLs when
the token has the required organization scopes/products.
"""
from __future__ import annotations

from app.schemas.post import Platform
from app.services.social_accounts.base import OAuthProvider, OAuthTokens, ProfileInfo

# Base scopes for sign-in + personal posting.
PERSONAL_SCOPES = ["openid", "profile", "email", "w_member_social"]
# Organization scopes for Company Page discovery/publishing/analytics.
ORG_SCOPES = ["r_organization_admin", "w_organization_social", "r_organization_social"]


class LinkedInProvider(OAuthProvider):
    platform = Platform.linkedin
    slug = "linkedin"

    authorize_endpoint = "https://www.linkedin.com/oauth/v2/authorization"
    token_endpoint = "https://www.linkedin.com/oauth/v2/accessToken"
    # Default to personal scopes. Organization connect flow requests ORG_SCOPES too.
    scopes = PERSONAL_SCOPES
    required_scopes = ["openid", "profile", "w_member_social"]
    scope_separator = " "
    token_auth = "body"

    def scopes_for_intent(self, intent: str | None) -> list[str]:
        if (intent or "").lower() == "organization":
            return PERSONAL_SCOPES + ORG_SCOPES
        return PERSONAL_SCOPES

    def required_scopes_for(self, account) -> list[str]:  # type: ignore[override]
        if str(account.account_id).startswith("org:"):
            return ["openid", "profile", "w_member_social", *ORG_SCOPES]
        return list(self.required_scopes)

    def authorize_url(self, *, state: str, code_challenge: str | None = None, intent: str | None = None) -> str:
        from urllib.parse import urlencode
        scopes = self.scopes_for_intent(intent)
        params = {
            "client_id": self.client_id or "",
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": self.scope_separator.join(scopes),
            "state": state,
            **self.authorize_params,
        }
        if self.use_pkce and code_challenge:
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
        return f"{self.authorize_endpoint}?{urlencode(params)}"

    async def fetch_profile(self, tokens: OAuthTokens) -> ProfileInfo:
        data = await self._get_json(
            "https://api.linkedin.com/v2/userinfo", token=tokens.access_token
        )
        member_id = str(data.get("sub", ""))
        return ProfileInfo(
            account_id=member_id,
            username=data.get("email") or data.get("name"),
            display_name=data.get("name"),
            profile_picture=data.get("picture"),
            platform_user_id=member_id or None,
        )
