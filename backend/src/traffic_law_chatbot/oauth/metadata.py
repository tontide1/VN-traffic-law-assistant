"""Metadata discovery OAuth 2.1 cho MCP: resource và authorization server."""

from __future__ import annotations

from traffic_law_chatbot.config import Settings

MCP_OAUTH_SCOPE = "mcp:read"
MCP_RESOURCE_PATH = "/mcp"
PROTECTED_RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
AUTHORIZATION_SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server"
OAUTH_AUTHORIZATION_PATH = "/oauth/authorize"
OAUTH_TOKEN_PATH = "/oauth/token"
OAUTH_REGISTRATION_PATH = "/oauth/register"
OAUTH_GRANT_TYPES = ("authorization_code", "refresh_token")
OAUTH_RESPONSE_TYPES = ("code",)


def issuer_url(settings: Settings) -> str:
    issuer = settings.mcp_oauth_issuer
    if not issuer:
        raise RuntimeError("MCP_OAUTH_ISSUER chưa được cấu hình cho chế độ oauth")
    return issuer


def resource_url(settings: Settings) -> str:
    return f"{issuer_url(settings)}{MCP_RESOURCE_PATH}"


def protected_resource_metadata_url(settings: Settings) -> str:
    return f"{issuer_url(settings)}{PROTECTED_RESOURCE_METADATA_PATH}"


def oauth_www_authenticate_header(settings: Settings) -> str:
    return f'Bearer resource_metadata="{protected_resource_metadata_url(settings)}"'


def oauth_insufficient_scope_header(settings: Settings) -> str:
    return (
        f'Bearer error="insufficient_scope", scope="{MCP_OAUTH_SCOPE}", '
        f'resource_metadata="{protected_resource_metadata_url(settings)}"'
    )


def protected_resource_metadata(settings: Settings) -> dict[str, object]:
    issuer = issuer_url(settings)
    return {
        "resource": f"{issuer}{MCP_RESOURCE_PATH}",
        "authorization_servers": [issuer],
        "scopes_supported": [MCP_OAUTH_SCOPE],
        "bearer_methods_supported": ["header"],
    }


def authorization_server_metadata(settings: Settings) -> dict[str, object]:
    issuer = issuer_url(settings)
    return {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}{OAUTH_AUTHORIZATION_PATH}",
        "token_endpoint": f"{issuer}{OAUTH_TOKEN_PATH}",
        "registration_endpoint": f"{issuer}{OAUTH_REGISTRATION_PATH}",
        "scopes_supported": [MCP_OAUTH_SCOPE],
        "response_types_supported": list(OAUTH_RESPONSE_TYPES),
        "grant_types_supported": list(OAUTH_GRANT_TYPES),
        "token_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": ["S256"],
        "authorization_response_iss_parameter_supported": True,
    }
