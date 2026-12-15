"""LinkedIn destination discovery for company page publishing."""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.models.user import User
from app.schemas.post import Platform
from app.schemas.social_account import AccountStatus
from app.services.social import linkedin_api
from app.services.social_accounts.service import ConnectError, effective_status, get_account

logger = logging.getLogger(__name__)


def _selected_org_id(account) -> str | None:
    raw = (account.page_id or '').strip()
    if raw.startswith('org:'):
        raw = raw[4:]
    return raw or None


def _best_linkedin_account(db: Session, user: User):
    from app.repositories import SocialAccountRepository
    repo = SocialAccountRepository(db)
    personal = repo.get_linkedin_personal(user.id)
    if personal and effective_status(personal) == AccountStatus.connected:
        return personal
    rows = repo.list_for_platform(user.id, Platform.linkedin)
    for row in rows:
        if effective_status(row) == AccountStatus.connected:
            return row
    return personal or (rows[0] if rows else None)


async def list_destinations(db: Session, user: User) -> dict[str, Any]:
    account = _best_linkedin_account(db, user)
    if account is None:
        raise ConnectError("LinkedIn is not connected.", 404)
    if effective_status(account) != AccountStatus.connected:
        raise ConnectError("LinkedIn is not connected.", 400)

    granted = set((account.scopes or "").split())
    selected_org_id = _selected_org_id(account)
    personal = {
        "type": "personal",
        "label": account.display_name or account.username or "LinkedIn personal profile",
        "account_id": account.account_id,
        "author_urn": linkedin_api.person_urn(account.account_id),
        "username": account.username,
        "available": True,
        "destination": {"linkedin": {"destination": "personal"}},
    }

    from app.repositories import SocialAccountRepository
    repo = SocialAccountRepository(db)
    personal_row = repo.get_linkedin_personal(user.id)
    org_rows = [r for r in repo.list_for_platform(user.id, Platform.linkedin) if str(r.account_id).startswith('org:')]
    connected_org_ids = {str(r.account_id).split(':',1)[1] for r in org_rows}

    result: dict[str, Any] = {
        "connected": True,
        "personal_connected": bool(personal_row and effective_status(personal_row) == AccountStatus.connected),
        "connected_organization_ids": sorted(connected_org_ids),
        "account": {
            "id": account.id,
            "account_id": account.account_id,
            "username": account.username,
            "display_name": account.display_name,
            "scopes": sorted(granted),
        },
        "personal": personal,
        "organizations": [],
        "organization_access": {
            "available": False,
            "reason": None,
            "required_for_publishing": ["w_organization_social"],
            "required_for_analytics": [
                "r_organization_social",
                "rw_organization_admin or r_organization_admin (endpoint/app dependent)",
            ],
        },
    }

    try:
        acls = await linkedin_api.list_organization_acls(access_token=account.access_token)
    except linkedin_api.LinkedInAPIError as exc:
        result["organization_access"]["reason"] = (
            "Cannot list Company Pages with current LinkedIn token/app access. "
            f"LinkedIn: {exc.message}. "
            "Reauthorize LinkedIn after enabling required products/scopes."
        )
        result["organization_access"]["linkedin_error"] = {
            "status_code": exc.status_code,
            "message": exc.message,
            "linkedin_code": exc.code,
            "auth_error": exc.is_auth_error,
        }
        return result

    orgs = []
    for acl in acls:
        org_id = linkedin_api.organization_id_from_urn(acl.get("organization"))
        state = str(acl.get("state") or "")
        if not org_id or (state and state.upper() != "APPROVED"):
            continue
        role = str(acl.get("role") or "")
        item = {
            "type": "organization",
            "organization_id": org_id,
            "organization_urn": linkedin_api.organization_urn(org_id),
            "role": role,
            "state": state,
            "name": f"Organization {org_id}",
            "vanity_name": None,
            "can_publish": "w_organization_social" in granted,
            "can_read_analytics": "r_organization_social" in granted,
            "available_for_publishing": "w_organization_social" in granted,
            "destination": {
                "linkedin": {"destination": "organization", "organization_id": org_id}
            },
        }
        try:
            org = await linkedin_api.get_organization(
                access_token=account.access_token, organization_id=org_id
            )
            item["name"] = _org_name(org) or item["name"]
            item["vanity_name"] = org.get("vanityName")
            localized = org.get("localizedName")
            if isinstance(localized, str) and localized.strip():
                item["localized_name"] = localized.strip()
        except linkedin_api.LinkedInAPIError as exc:
            item["lookup_error"] = exc.message
            item["lookup_error_status"] = exc.status_code
        orgs.append(item)

    result["organizations"] = orgs
    result["organization_access"]["available"] = True
    result["organization_access"]["reason"] = (
        None
        if orgs
        else "No APPROVED organization admin roles found for this LinkedIn member."
    )
    return result


def _org_name(org: dict) -> str | None:
    localized = org.get("localizedName")
    if isinstance(localized, str) and localized.strip():
        return localized.strip()
    name = org.get("name")
    if isinstance(name, dict):
        localized = name.get("localized")
        if isinstance(localized, dict):
            for value in localized.values():
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return None
