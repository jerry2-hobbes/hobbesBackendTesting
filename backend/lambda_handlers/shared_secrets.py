"""
Shared secrets loading for Lambda handlers.

Fetches secrets from AWS Secrets Manager and sets them as environment
variables so the rest of the codebase (which reads ``os.environ``) works
unchanged.  Runs once per Lambda container cold start.
"""

import json
import logging
import os

logger = logging.getLogger(__name__)

_secrets_loaded = False


def load_secrets() -> None:
    """Load secrets from Secrets Manager into env vars (idempotent)."""
    global _secrets_loaded
    if _secrets_loaded:
        return

    import boto3

    region = os.environ.get("AWS_REGION", "us-west-2")
    prefix = os.environ.get("SECRET_PREFIX", "")
    if not prefix:
        logger.warning("SECRET_PREFIX not set — skipping secrets loading")
        _secrets_loaded = True
        return

    client = boto3.client("secretsmanager", region_name=region)

    # Map of Secrets Manager secret name → how to unpack into env vars.
    # For JSON secrets: {secret_name: {json_key: ENV_VAR_NAME, ...}}
    # For plain-text secrets: {secret_name: "ENV_VAR_NAME"}
    secret_mappings: dict[str, dict[str, str] | str] = {
        f"{prefix}-SupabaseDbSecret": {
            "host": "SUPABASE_DB_HOST",
            "port": "SUPABASE_DB_PORT",
            "database": "SUPABASE_DB_NAME",
            "username": "SUPABASE_DB_USER",
            "password": "SUPABASE_DB_PASSWORD",
        },
        f"{prefix}-SupabaseAuthSecret": {
            "url": "SUPABASE_URL",
            "serviceKey": "SUPABASE_SERVICE_KEY",
            "anonKey": "SUPABASE_ANON_KEY",
        },
        f"{prefix}-Langfuse": {
            "publicKey": "LANGFUSE_PUBLIC_KEY",
            "secretKey": "LANGFUSE_SECRET_KEY",
        },
        f"{prefix}-OpenAIApiKey": {
            "apiKey": "OPENAI_API_KEY",
        },
        f"{prefix}-AnthropicApiKey": "ANTHROPIC_API_KEY",
        f"{prefix}-GeminiApiKey": "GEMINI_API_KEY",
        f"{prefix}-CartesiaApiKey": "CARTESIA_API_KEY",
    }

    for secret_name, mapping in secret_mappings.items():
        try:
            resp = client.get_secret_value(SecretId=secret_name)
            secret_str = resp["SecretString"]

            if isinstance(mapping, str):
                # Plain-text secret → single env var
                os.environ[mapping] = secret_str
            else:
                # JSON secret → multiple env vars
                secret_json = json.loads(secret_str)
                for json_key, env_var in mapping.items():
                    if json_key in secret_json:
                        os.environ[env_var] = str(secret_json[json_key])
        except Exception as e:
            logger.error("Failed to load secret %s: %s", secret_name, e)

    _secrets_loaded = True
    logger.info("Secrets loaded from Secrets Manager")
