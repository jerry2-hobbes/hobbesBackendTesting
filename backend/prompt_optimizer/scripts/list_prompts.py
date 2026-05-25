"""List prompts and check for org-specific ones."""

import asyncio
import os

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), "../../../.env"))

from langfuse import Langfuse


async def main():
    public_key = os.environ.get("LANGFUSE_PUBLIC_KEY")
    secret_key = os.environ.get("LANGFUSE_SECRET_KEY")
    base_url = os.environ.get("LANGFUSE_HOST", "https://us.cloud.langfuse.com")
    
    client = Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        host=base_url,
    )
    
    # Fetch prompts via the Langfuse typed API client
    response = client.api.prompts.list(limit=100)
    prompts = response.data or []
    
    print(f"\nFound {len(prompts)} prompts:")
    for p in prompts:
        name = getattr(p, "name", "unknown")
        labels = getattr(p, "labels", [])
        print(f"  - {name}")
        print(f"      Labels: {labels}")
        if "aaca0efd" in name:
            print(f"      *** MATCHES ORG ID ***")


if __name__ == "__main__":
    asyncio.run(main())
