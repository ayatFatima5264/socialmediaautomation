"""Social Accounts orchestration — the business logic behind the routes.

Ties together the repository (persistence), the OAuth providers (platform I/O)
and the connect/refresh/disconnect rules. Routes stay thin; the rules live here.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.timeutils import utcnow
from app.models.pending_connection import PendingConnection
from app.models.social_account import SocialAccount
from app.models.user import User
from app.repositories import SocialAccountRepository
from app.schemas.post import Platform
from app.schemas.social_account import (
    AccountCandidate,
    AccountsOverview,
    AccountStatus,
    PendingConnectionRead,
    PlatformSummary,
    SocialAccountRead,
)
from app.services.social_accounts import avatar, oauth_state, pending
from app.services.social_accounts.base import (
    OAuthError,
    OAuthProvider,
    OAuthTokens,
    ProfileInfo,
    generate_pkce_pair,
)
from app.services.social_accounts.registry import (
    PROVIDERS,
    get_provider,
    provider_for_slug,
)

logger = logging.getLogger(__name__)


class ConnectError(Exception):
    """A connect/refresh could not proceed; carries an HTTP status + message."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class CallbackResult:
    """Outcome of an OAuth callback.

    status "connected" — a single account was stored.
    status "select"    — several candidates; `pending_id` identifies the choice.
    """

    status: str
    platform: Platform
    pending_id: str | None = None


# --------------------------------------------------------------------------
# Serialization / status
# --------------------------------------------------------------------------
def effective_status(account: SocialAccount) -> AccountStatus:
    """The status to show the UI, accounting for expiry since it was stored."""
    # A token that will not decrypt reads as None (see app/core/crypto.py). The
    # row is intact but unusable, so report it as an error the user can act on
    # by reconnecting, rather than letting it look healthy until a post fails.
    if not account.access_token:
        return AccountStatus.error
    if (
        account.status == AccountStatus.connected.value
        and account.token_expires_at is not None
        and account.token_expires_at <= utcnow()
    ):
        return AccountStatus.token_expired
    try:
        return AccountStatus(account.status)
    except ValueError:
        return AccountStatus.error


def serialize(account: SocialAccount) -> SocialAccountRead:
    read = SocialAccountRead.model_validate(account)
    read.status = effective_status(account)
    read.reauth_required = reauth_required(account)
    return read


def build_overview(db: Session, user: User) -> AccountsOverview:
    repo = SocialAccountRepository(db)
    accounts = repo.list_for_user(user.id)
    by_platform: dict[str, list[SocialAccount]] = {}
    for a in accounts:
        by_platform.setdefault(a.platform, []).append(a)

    summary: list[PlatformSummary] = []
    for platform in Platform:
        rows = by_platform.get(platform.value, [])
        if not rows:
            summary.append(PlatformSummary(platform=platform, connected=False, status=AccountStatus.not_connected))
        else:
            # Connected if any destination is connected; show error/expired if none connected.
            statuses = [effective_status(a) for a in rows]
            if any(s == AccountStatus.connected for s in statuses):
                status = AccountStatus.connected
            elif any(s == AccountStatus.token_expired for s in statuses):
                status = AccountStatus.token_expired
            elif any(s == AccountStatus.error for s in statuses):
                status = AccountStatus.error
            else:
                status = statuses[0]
            summary.append(PlatformSummary(platform=platform, connected=True, status=status))

    reads = [serialize(a) for a in accounts]
    return AccountsOverview(
        accounts=reads,
        summary=summary,
        connected_count=len(accounts),
        total_platforms=len(Platform),
    )


def get_account(db: Session, user: User, platform: Platform) -> SocialAccount | None:
    return SocialAccountRepository(db).get(user.id, platform)


def get_linkedin_personal_account(db: Session, user: User) -> SocialAccount | None:
    return SocialAccountRepository(db).get_linkedin_personal(user.id)


def list_accounts_for_platform(db: Session, user: User, platform: Platform) -> list[SocialAccount]:
    return SocialAccountRepository(db).list_for_platform(user.id, platform)


def linkedin_destination_account(db: Session, user: User, *, destination: str, organization_id: str | None = None) -> SocialAccount | None:
    repo = SocialAccountRepository(db)
    if destination == "organization":
        if not organization_id:
            return None
        return repo.get_linkedin_org(user.id, organization_id)
    if destination == "personal":
        return repo.get_linkedin_personal(user.id)
    return None


# --------------------------------------------------------------------------
# Connect
# --------------------------------------------------------------------------
def start_connect(db: Session, user: User, platform: Platform, *, intent: str | None = None) -> dict:
    """Begin connecting a platform via real OAuth.

    Returns {"authorize_url": "..."} for redirect. For most platforms one
    account per platform is enforced. LinkedIn allows connecting multiple
    destinations (personal profile + company pages) under the same user.
    """
    repo = SocialAccountRepository(db)
    existing = repo.get(user.id, platform)
    if platform == Platform.linkedin:
        intent = (intent or "personal").lower().strip()
        if intent not in {"personal", "organization"}:
            raise ConnectError("LinkedIn connect intent must be 'personal' or 'organization'.", 422)
        existing_dest = (
            repo.get_linkedin_personal(user.id)
            if intent == "personal"
            else None
        )
        if intent == "personal" and existing_dest and effective_status(existing_dest) == AccountStatus.connected and not reauth_required(existing_dest):
            raise ConnectError("LinkedIn personal profile is already connected.", 409)
    elif (
        existing is not None
        and effective_status(existing) == AccountStatus.connected
        and not reauth_required(existing)
    ):
        raise ConnectError(
            f"{platform.value.capitalize()} account already connected.", status_code=409
        )

    provider = get_provider(platform)
    if not provider.is_configured:
        raise ConnectError(
            f"{platform.value.capitalize()} is not configured. Add its OAuth "
            "credentials to .env (see docs/OAUTH_CALLBACKS.md).",
            status_code=503,
        )

    extra_params = None
    if platform == Platform.linkedin and intent == "organization":
        # Force consent so user can grant org scopes on reauth.
        extra_params = {"prompt": "consent"}
    return _build_authorize_url(
        db, user, provider, intent=intent, extra_params=extra_params
    )


def _build_authorize_url(
    db: Session,
    user: User,
    provider: OAuthProvider,
    *,
    intent: str | None = None,
    extra_params: dict | None = None,
) -> dict:
    code_verifier = None
    code_challenge = None
    if provider.use_pkce:
        code_verifier, code_challenge = generate_pkce_pair()
    jti = oauth_state.new_jti()
    state = oauth_state.encode_state(
        user_id=user.id,
        slug=provider.slug,
        code_verifier=code_verifier,
        intent=intent,
        jti=jti,
    )
    oauth_state.mint_nonce(db, jti=jti, user_id=user.id, slug=provider.slug)
    # LinkedIn needs intent-specific scopes.
    if hasattr(provider, 'authorize_url') and provider.slug == 'linkedin':
        url = provider.authorize_url(state=state, code_challenge=code_challenge, intent=intent)  # type: ignore[call-arg]
    else:
        url = provider.authorize_url(state=state, code_challenge=code_challenge)
    params = dict(extra_params or {})
    if params:
        from urllib.parse import urlencode
        sep = '&' if '?' in url else '?'
        url = f"{url}{sep}{urlencode(params)}"
    return {"authorize_url": url, "state_jti": jti}


async def complete_callback(
    db: Session, slug: str, code: str, state: str, *, state_cookie: str | None = None
) -> CallbackResult:
    """Handle an OAuth redirect: verify state, exchange code, connect or choose."""
    provider = provider_for_slug(slug)
    if provider is None:
        raise ConnectError(f"Unknown platform '{slug}'.", status_code=404)

    try:
        decoded = oauth_state.decode_state(state)
    except Exception as exc:  # noqa: BLE001
        raise ConnectError("Invalid or expired authorization state.", 400) from exc

    if decoded["slug"] != slug:
        raise ConnectError("Authorization state does not match platform.", 400)

    user = db.get(User, decoded["user_id"])
    if user is None:
        raise ConnectError("Unknown user for this authorization.", 400)

    jti = decoded["jti"]
    if not oauth_state.verify_state_cookie(
        state_cookie,
        jti=jti,
        user_id=user.id,
        required=settings.is_production,
    ):
        raise ConnectError(
            "Authorization session does not match this browser. Please reconnect.",
            400,
        )
    if not oauth_state.consume_nonce(db, jti=jti, user_id=user.id, slug=slug):
        raise ConnectError("Invalid or expired authorization state.", 400)

    intent = (decoded.get("intent") or None)
    logger.info("OAuth callback: exchanging code for %s (user %s intent=%s)", slug, user.id, intent)
    tokens = await provider.exchange_code(code, code_verifier=decoded["code_verifier"])

    if provider.platform == Platform.linkedin:
        return await _complete_linkedin_callback(db, user, provider, tokens, intent=intent)

    accounts = await provider.list_accounts(tokens)
    if not accounts:
        logger.info("No connectable %s account for user %s", slug, user.id)
        raise ConnectError(provider.no_accounts_error, 400)

    if len(accounts) == 1:
        repo = SocialAccountRepository(db)
        await _cache_avatar(db, user, provider.platform, accounts[0])
        _upsert(repo, user, provider.platform, tokens=tokens, profile=accounts[0])
        logger.info("Connected %s account @%s (user %s)", provider.platform.value, accounts[0].username, user.id)
        return CallbackResult(status="connected", platform=provider.platform)

    row = pending.create(db, user_id=user.id, platform=provider.platform, tokens=tokens, candidates=accounts)
    logger.info("%s: %d candidate accounts for user %s awaiting selection", slug, len(accounts), user.id)
    return CallbackResult(status="select", platform=provider.platform, pending_id=row.id)


async def _complete_linkedin_callback(
    db: Session, user: User, provider: OAuthProvider, tokens: OAuthTokens, *, intent: str | None
) -> CallbackResult:
    profile = await provider.fetch_profile(tokens)
    intent = (intent or "personal").lower().strip()
    repo = SocialAccountRepository(db)

    if intent == "personal":
        await _cache_avatar(db, user, provider.platform, profile)
        _upsert(repo, user, provider.platform, tokens=tokens, profile=profile)
        logger.info("Connected LinkedIn personal profile %s (user %s)", profile.account_id, user.id)
        return CallbackResult(status="connected", platform=provider.platform)

    if intent == "organization":
        orgs = await _discover_linkedin_org_candidates(tokens, profile)
        if not orgs:
            raise ConnectError(
                "No LinkedIn Company Pages were found for this account. Confirm you are an admin of the page and that the LinkedIn app has required organization products/scopes, then reconnect.",
                400,
            )
        if len(orgs) == 1:
            await _cache_avatar(db, user, provider.platform, orgs[0])
            _upsert(repo, user, provider.platform, tokens=tokens, profile=orgs[0])
            logger.info("Connected LinkedIn org %s (user %s)", orgs[0].account_id, user.id)
            return CallbackResult(status="connected", platform=provider.platform)
        row = pending.create(db, user_id=user.id, platform=provider.platform, tokens=tokens, candidates=orgs)
        return CallbackResult(status="select", platform=provider.platform, pending_id=row.id)

    raise ConnectError("Unknown LinkedIn connection intent.", 400)


async def _discover_linkedin_org_candidates(tokens: OAuthTokens, member_profile: ProfileInfo) -> list[ProfileInfo]:
    from app.services.social import linkedin_api

    try:
        acls = await linkedin_api.list_organization_acls(access_token=tokens.access_token)
    except linkedin_api.LinkedInAPIError as exc:
        raise ConnectError(
            "LinkedIn organization access could not be verified. The app may be missing LinkedIn Community Management/product access or required scopes (r_organization_admin, w_organization_social, r_organization_social). "
            f"LinkedIn: {exc.message}",
            400,
        ) from exc

    candidates: list[ProfileInfo] = []
    seen: set[str] = set()
    for acl in acls:
        org_id = linkedin_api.organization_id_from_urn(acl.get("organization"))
        state = str(acl.get("state") or "")
        role = str(acl.get("role") or "")
        if not org_id or org_id in seen:
            continue
        if state and state.upper() != "APPROVED":
            continue
        if role and "ADMIN" not in role.upper():
            continue
        seen.add(org_id)
        name = f"Organization {org_id}"
        vanity = None
        try:
            org = await linkedin_api.get_organization(access_token=tokens.access_token, organization_id=org_id)
            localized = org.get("localizedName")
            if isinstance(localized, str) and localized.strip():
                name = localized.strip()
            vanity = org.get("vanityName") or None
        except linkedin_api.LinkedInAPIError:
            pass
        candidates.append(
            ProfileInfo(
                account_id=f"org:{org_id}",
                username=vanity or org_id,
                display_name=name,
                profile_picture=member_profile.profile_picture,
                page_id=org_id,
                page_name=f"Company Page ({role.replace('_', ' ').title() or 'Admin'})",
                platform_user_id=member_profile.platform_user_id or member_profile.account_id,
            )
        )
    return candidates


# --------------------------------------------------------------------------
# Multi-account selection
# --------------------------------------------------------------------------
def get_pending(db: Session, user: User, pending_id: str) -> PendingConnectionRead:
    """Return the candidate accounts for a pending selection (no tokens)."""
    row = pending.get(db, pending_id, user.id)
    if row is None:
        raise ConnectError("This account selection has expired. Please reconnect.", 404)
    candidates = [
        AccountCandidate(
            account_id=c.account_id,
            username=c.username,
            display_name=c.display_name,
            profile_picture=c.profile_picture,
            page_name=c.page_name,
        )
        for c in pending.candidates_of(row)
    ]
    return PendingConnectionRead(
        id=row.id, platform=Platform(row.platform), candidates=candidates
    )


async def select_account(
    db: Session, user: User, pending_id: str, account_id: str
) -> SocialAccount:
    """Finish a multi-account connect: store the chosen candidate only."""
    row = pending.get(db, pending_id, user.id)
    if row is None:
        raise ConnectError("This account selection has expired. Please reconnect.", 404)

    chosen = next(
        (c for c in pending.candidates_of(row) if c.account_id == account_id), None
    )
    if chosen is None:
        raise ConnectError("That account is not part of this selection.", 400)

    platform = Platform(row.platform)
    repo = SocialAccountRepository(db)
    await _cache_avatar(db, user, platform, chosen)
    account = _upsert(repo, user, platform, tokens=pending.tokens_of(row), profile=chosen)
    pending.delete(db, row)
    logger.info(
        "Connected %s account @%s (user %s) via selection",
        platform.value, chosen.username, user.id,
    )
    return account


# --------------------------------------------------------------------------
# Scope / re-authorization
# --------------------------------------------------------------------------
def granted_scopes(account: SocialAccount) -> set[str]:
    """Parse the provider's raw granted scopes (comma and/or whitespace)."""
    return {
        scope.strip().lower()
        for scope in re.split(r"[,\s]+", account.scopes or "")
        if scope.strip()
    }


def missing_required_scopes(account: SocialAccount) -> list[str]:
    """Required scopes the account's stored token was NOT granted.

    Compares the platform provider's required scopes against the scopes the
    provider actually returned at connect time. An account connected before a
    scope became required has it missing (its stored scopes are NULL or lack the
    entry), which is exactly the reconnect case. Providers with no required
    scopes never match.
    """
    provider = get_provider(Platform(account.platform))
    required = provider.required_scopes_for(account)
    if not required:
        return []
    granted = granted_scopes(account)
    return [scope for scope in required if scope.lower() not in granted]


def reauth_required(account: SocialAccount) -> bool:
    """True if the account must be reconnected to grant a newly-required scope.

    This never disconnects the account — it only signals that re-authorization is
    needed (e.g. X's media.write for image/video posting). Text-only publishing
    keeps working, so the account stays connected.
    """
    return bool(missing_required_scopes(account))


# --------------------------------------------------------------------------
# Token lifecycle (used by publishers before calling a platform API)
# --------------------------------------------------------------------------
def token_needs_refresh(account: SocialAccount, *, leeway_seconds: int = 120) -> bool:
    """True if the account's access token is expired or about to expire.

    Only refreshable accounts qualify: one with no known expiry (a long-lived
    token) is left untouched, as is one with no refresh token — unless the
    platform renews the access token itself (Meta's Instagram/Threads), where
    there is no separate refresh token to store. `leeway_seconds` gives callers a
    margin so they refresh just before a token would lapse mid-request.
    """
    if account.token_expires_at is None:
        return False
    if not account.refresh_token and not _self_refreshing(account):
        return False
    return account.token_expires_at <= utcnow() + timedelta(seconds=leeway_seconds)


def _self_refreshing(account: SocialAccount) -> bool:
    """True when the platform renews its access token instead of issuing a
    refresh token, so `refresh()` takes the access token."""
    provider = get_provider(Platform(account.platform))
    return bool(getattr(provider, "refresh_uses_access_token", False))


async def refresh_tokens(db: Session, account: SocialAccount) -> SocialAccount:
    """Force-refresh an account's OAuth tokens and persist them, in place.

    Reuses the platform provider's `refresh()` and the shared token-application
    logic so publishers never duplicate token handling. Persists immediately so a
    later failure in the same request can't lose a freshly rotated refresh token.
    Raises OAuthError if there is no refresh token or the provider refresh fails.
    """
    provider = get_provider(Platform(account.platform))
    # Meta's Instagram/Threads renew the access token itself — there is no
    # separate refresh token to require.
    if provider.refresh_uses_access_token:
        token_arg = account.access_token
    elif account.refresh_token:
        token_arg = account.refresh_token
    else:
        raise OAuthError("No refresh token stored — reconnect the account.")
    tokens = await provider.refresh(token_arg)
    _apply_tokens(account, tokens)
    account.last_synced_at = utcnow()
    db.commit()
    db.refresh(account)
    return account


# --------------------------------------------------------------------------
# Refresh
# --------------------------------------------------------------------------
async def refresh_account(db: Session, user: User, platform: Platform, account_id: str | None = None) -> SocialAccount:
    repo = SocialAccountRepository(db)
    account = repo.get_by_account_id(user.id, platform, account_id) if account_id else repo.get(user.id, platform)
    if account is None:
        raise ConnectError(f"{platform.value.capitalize()} is not connected.", 404)

    provider = get_provider(platform)
    if not provider.is_configured:
        raise ConnectError(
            f"{platform.value.capitalize()} is not configured — cannot refresh.", 503
        )

    tokens = OAuthTokens(
        access_token=account.access_token, refresh_token=account.refresh_token
    )

    # Renew the token only where the platform actually offers it. Meta's
    # Facebook and Instagram renew the long-lived access token itself via
    # `fb_exchange_token`, as do Threads via `th_refresh_token`.
    renewed = False
    if account.refresh_token or provider.refresh_uses_access_token:
        try:
            # Meta/Threads renew the long-lived access token itself.
            token_arg = (
                account.access_token
                if provider.refresh_uses_access_token
                else account.refresh_token
            )
            tokens = await provider.refresh(token_arg)
        except (OAuthError, NotImplementedError) as exc:
            account.status = AccountStatus.error.value
            repo.save(account)
            raise ConnectError(f"Refresh failed: {exc}", 400) from exc
        _apply_tokens(account, tokens)
        renewed = True

    # Whatever happened to the token, a sync re-reads the profile: display names
    # change, and platform avatar URLs are signed and expire, so this is the
    # moment to take a fresh copy of the picture.
    read_profile = await _resync_profile(db, user, account, provider, tokens)

    # With no token to renew, reading the profile *is* the health check. If that
    # call was rejected the stored token is dead, and reporting "synced" would
    # hide the one thing the user needs to act on.
    if not renewed and not read_profile:
        account.status = AccountStatus.error.value
        repo.save(account)
        raise ConnectError(
            f"{platform.value.capitalize()} rejected the stored token — reconnect it.",
            400,
        )

    account.status = AccountStatus.connected.value
    account.last_synced_at = utcnow()
    return repo.save(account)


# --------------------------------------------------------------------------
# Disconnect
# --------------------------------------------------------------------------
def disconnect(db: Session, user: User, platform: Platform, account_id: str | None = None) -> None:
    repo = SocialAccountRepository(db)
    if account_id:
        account = repo.get_by_account_id(user.id, platform, account_id)
    elif platform == Platform.linkedin:
        # Avoid ambiguous delete when multiple LinkedIn destinations exist.
        rows = repo.list_for_platform(user.id, platform)
        if len(rows) > 1:
            raise ConnectError("Select which LinkedIn destination to disconnect.", 400)
        account = rows[0] if rows else None
    else:
        account = repo.get(user.id, platform)
    if account is None:
        raise ConnectError(f"{platform.value.capitalize()} is not connected.", 404)
    repo.delete(account)


# --------------------------------------------------------------------------
# Internals
# --------------------------------------------------------------------------
async def _cache_avatar(
    db: Session, user: User, platform: Platform, profile: ProfileInfo
) -> None:
    """Swap the provider's avatar URL for a copy we host, in place on `profile`.

    Platform avatar links are signed and expire — see services/social_accounts/
    avatar.py. Doing this before `_upsert` means the row never stores a URL that
    will 404 in a fortnight.
    """
    existing = SocialAccountRepository(db).get(user.id, platform)
    profile.profile_picture = await avatar.cache_avatar(
        db,
        user_id=user.id,
        url=profile.profile_picture,
        previous=existing.profile_picture if existing else None,
    )


async def _resync_profile(
    db: Session,
    user: User,
    account: SocialAccount,
    provider: OAuthProvider,
    tokens: OAuthTokens,
) -> bool:
    """Re-read the connected profile and copy anything that has drifted.

    Returns True when the platform answered, whether or not anything changed —
    the caller uses that as a liveness signal for the stored token.

    Matched by `account_id`, never by position: one login can expose several
    accounts (Instagram Business accounts across Pages), and taking the first
    one would quietly rename the card to a different account. If the connected
    account isn't in the list we leave the stored profile alone.
    """
    try:
        candidates = await provider.list_accounts(tokens)
    except (OAuthError, NotImplementedError) as exc:
        logger.warning(
            "Could not re-read the %s profile for user %s: %s",
            account.platform, user.id, exc,
        )
        return False

    fresh = next((c for c in candidates if c.account_id == account.account_id), None)
    if fresh is None:
        logger.info(
            "%s account %s was not in the re-read profile list — leaving it as is",
            account.platform, account.account_id,
        )
        return True

    if fresh.username:
        account.username = fresh.username
    if fresh.display_name:
        account.display_name = fresh.display_name
    picture = await avatar.cache_avatar(
        db, user_id=user.id, url=fresh.profile_picture, previous=account.profile_picture
    )
    if picture:
        account.profile_picture = picture
    return True


def _upsert(
    repo: SocialAccountRepository,
    user: User,
    platform: Platform,
    *,
    tokens: OAuthTokens,
    profile: ProfileInfo,
) -> SocialAccount:
    account_id = profile.account_id or f"{platform.value}:{user.id}"
    account = repo.get_by_account_id(user.id, platform, account_id)
    if account is None and platform != Platform.linkedin:
        account = repo.get(user.id, platform)
    is_new = account is None
    if account is None:
        account = SocialAccount(user_id=user.id, platform=platform.value)

    _apply_tokens(account, tokens)
    account.scopes = pending.raw_scope(tokens)
    account.account_id = account_id
    if profile.page_id is not None:
        account.page_id = profile.page_id
    elif platform == Platform.linkedin and str(account_id).startswith("org:"):
        account.page_id = account_id.split(":", 1)[1]
    if profile.platform_user_id is not None:
        account.platform_user_id = profile.platform_user_id
    account.username = profile.username
    account.display_name = profile.display_name
    account.profile_picture = profile.profile_picture
    account.status = AccountStatus.connected.value
    account.last_synced_at = utcnow()
    if is_new or account.connected_at is None:
        account.connected_at = utcnow()
    try:
        return repo.add(account) if is_new else repo.save(account)
    except IntegrityError as exc:
        repo.db.rollback()
        raise ConnectError(f"{platform.value.capitalize()} destination already connected.", 409) from exc


def _apply_tokens(account: SocialAccount, tokens: OAuthTokens) -> None:
    account.access_token = tokens.access_token
    if tokens.refresh_token:
        account.refresh_token = tokens.refresh_token
    account.token_expires_at = (
        utcnow() + timedelta(seconds=tokens.expires_in) if tokens.expires_in else None
    )
