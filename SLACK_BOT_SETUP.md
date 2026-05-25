# Slack Bot Setup Guide

This guide will walk you through setting up the Hobbes AI Slack bot integration.

## Overview

The Slack bot allows users to interact with Hobbes AI directly from Slack. It supports:
- **@mentions** in channels
- **Direct messages** to the bot
- **Slash commands** (`/ask-hobbes`)

The bot uses the `/api/public/org-ask` endpoint to answer questions about customer sessions.

## Prerequisites

1. A Slack workspace with admin permissions
2. Hobbes backend running and accessible
3. PostgreSQL database with migrations applied

## Step 1: Install Dependencies

```bash
cd backend
uv pip install --system .
```

This installs `slack-bolt>=1.18.0` which is now in `pyproject.toml`.

## Step 2: Run Database Migration

Apply the migration to create the `slack_integrations` table:

```bash
# Using Supabase CLI
supabase db push

# Or directly with psql
psql $DATABASE_URL -f supabase/migrations/20251007120000_create_slack_integrations_table.sql
```

## Step 3: Create Slack App

1. Go to https://api.slack.com/apps
2. Click **"Create New App"** → **"From scratch"**
3. Name: `Hobbes AI Assistant`
4. Select your workspace

### Configure OAuth & Permissions

1. Navigate to **"OAuth & Permissions"** in the sidebar
2. Add these **Bot Token Scopes**:
   - `app_mentions:read` - Receive @mentions
   - `chat:write` - Send messages
   - `im:history` - Read DM messages
   - `im:write` - Send DMs
   - `commands` - Use slash commands

3. Click **"Install to Workspace"** at the top
4. Authorize the app
5. Copy the **Bot User OAuth Token** (starts with `xoxb-`)

### Configure Event Subscriptions

1. Navigate to **"Event Subscriptions"**
2. Enable Events
3. Set **Request URL**: `https://your-backend-domain.com/api/slack/events`
   - For local dev, use ngrok: `https://abc123.ngrok.io/api/slack/events`
4. Under **Subscribe to bot events**, add:
   - `app_mention` - When someone @mentions the bot
   - `message.im` - When someone DMs the bot
5. Save Changes

### Configure Slash Commands

1. Navigate to **"Slash Commands"**
2. Click **"Create New Command"**
3. Command: `/ask-hobbes`
4. Request URL: `https://your-backend-domain.com/api/slack/commands`
5. Short Description: `Ask Hobbes AI about customer sessions`
6. Usage Hint: `your question here`
7. Save

### Get App Credentials

1. Navigate to **"Basic Information"**
2. Under **App Credentials**, copy:
   - **Signing Secret**
3. Navigate to **"OAuth & Permissions"**
4. Copy the **Bot User OAuth Token** (if you haven't already)

## Step 4: Configure Environment Variables

Add these to your `.env` file:

```bash
# Slack Bot Configuration
SLACK_BOT_TOKEN=xoxb-your-bot-token
SLACK_SIGNING_SECRET=your-signing-secret

# Optional: Frontend URL for session replay links
FRONTEND_URL=https://your-frontend-domain.com
```

## Step 5: Register Slack Integration in Database

You need to link your Slack workspace to a Hobbes organization.

### Get Slack Team ID

1. In Slack, click your workspace name → **Settings & administration** → **Workspace settings**
2. The workspace ID is in the URL: `https://app.slack.com/client/T12345678/...`
   - The `T12345678` is your team ID

### Insert Integration Record

```sql
INSERT INTO slack_integrations (
    organization_id,
    slack_team_id,
    slack_team_name,
    bot_user_id,
    active
) VALUES (
    'your-organization-uuid',
    'T12345678',  -- Your Slack team ID
    'Your Workspace Name',
    NULL,  -- Bot user ID (optional, can be found in Slack app settings)
    true
);
```

**Finding your organization_id:**
```sql
SELECT id, name FROM organizations;
```

## Step 6: Start the Backend

```bash
cd backend
python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

Or using the Docker setup:
```bash
docker-compose up
```

## Step 7: Test the Integration

### Health Check

```bash
curl https://your-backend-domain.com/api/slack/health
```

Expected response:
```json
{
  "status": "ok",
  "configured": true
}
```

### Test in Slack

1. **Direct Message**: Send a DM to the bot
   - Example: `What were the top issues yesterday?`

2. **@Mention in Channel**: Invite the bot to a channel and mention it
   - Example: `@Hobbes AI Assistant show me sessions with high friction`

3. **Slash Command**:
   - Example: `/ask-hobbes how many users abandoned checkout?`

## Local Development with ngrok

For local development, use ngrok to expose your local server:

```bash
# Terminal 1: Start backend
cd backend
python -m uvicorn main:app --host 0.0.0.0 --port 8000

# Terminal 2: Start ngrok
ngrok http 8000
```

Use the ngrok URL in your Slack app configuration:
- Event Subscriptions: `https://abc123.ngrok.io/api/slack/events`
- Slash Commands: `https://abc123.ngrok.io/api/slack/commands`

## Production Deployment

### Using Your Existing ECS Setup

The Slack bot is now part of your main FastAPI app, so it deploys with your existing pipeline.

1. Update environment variables in AWS ECS task definition:
   ```json
   {
     "name": "SLACK_BOT_TOKEN",
     "value": "xoxb-..."
   },
   {
     "name": "SLACK_SIGNING_SECRET",
     "value": "your-secret"
   }
   ```

2. Deploy via GitHub Actions (existing workflow)

3. Update Slack app Event Subscriptions and Slash Commands URLs to production domain

### Security Considerations

1. **Token Storage**: Consider using AWS Secrets Manager for production
   ```python
   import boto3

   def get_slack_token():
       client = boto3.client('secretsmanager')
       response = client.get_secret_value(SecretId='slack-bot-token')
       return response['SecretString']
   ```

2. **Rate Limiting**: Slack has rate limits - consider adding Redis-based rate limiting

3. **Encryption**: The `bot_access_token_encrypted` field should store encrypted tokens
   - Implement encryption before storing in production

## Troubleshooting

### Bot not responding

1. Check health endpoint: `GET /api/slack/health`
2. Check logs for errors:
   ```bash
   docker logs -f container_name | grep SlackBot
   ```
3. Verify Slack app Event Subscriptions URL is reachable
4. Check database for slack_integrations record

### "Configuration error" message

- Ensure `slack_integrations` table has a record for your Slack team
- Verify `organization_id` matches an existing organization
- Check `active` is set to `true`

### "Invalid API key" when calling org-ask

- The Slack integration uses the public org-ask endpoint which requires proper setup
- Ensure the organization has the necessary data in the database

### Events not being received

1. Go to Slack App Settings → **Event Subscriptions**
2. Click **"Retry"** next to failed events
3. Check that Request URL shows a green checkmark
4. Verify ngrok tunnel is still running (for local dev)

## Advanced Configuration

### Custom Base URL for Session Links

Set in the `slack_integrations.settings` JSON field:

```sql
UPDATE slack_integrations
SET settings = jsonb_build_object('base_url', 'https://app.yourdomain.com')
WHERE slack_team_id = 'T12345678';
```

### Multiple Workspaces

You can connect multiple Slack workspaces to different organizations:

```sql
-- Workspace 1 → Org 1
INSERT INTO slack_integrations (organization_id, slack_team_id, slack_team_name, active)
VALUES ('org-uuid-1', 'T11111111', 'Company A Workspace', true);

-- Workspace 2 → Org 2
INSERT INTO slack_integrations (organization_id, slack_team_id, slack_team_name, active)
VALUES ('org-uuid-2', 'T22222222', 'Company B Workspace', true);
```

## Architecture

```
Slack → Webhook → FastAPI Router → Slack Bolt Handler
                        ↓
                  SlackBotService
                        ↓
              run_public_org_ask()
                        ↓
                  AI Response
                        ↓
               format_slack_response()
                        ↓
                  Back to Slack
```

### Key Files

- `backend/slack_bot/api.py` - FastAPI router and middleware
- `backend/slack_bot/handlers.py` - Slack event handlers
- `backend/slack_bot/service.py` - Business logic
- `backend/slack_bot/formatter.py` - Response formatting
- `backend/db/models/slack_integration.py` - Database model

## Next Steps

1. **Add OAuth Flow**: Create an endpoint for installing the app via OAuth
2. **Admin Dashboard**: Build UI to manage Slack integrations
3. **Analytics**: Track bot usage and popular queries
4. **Rich Interactions**: Add buttons, modals, and interactive components
5. **Thread Support**: Enable conversation threads for multi-turn interactions

## Support

For issues or questions:
1. Check logs: `grep SlackBot /var/log/backend.log`
2. Test health endpoint: `GET /api/slack/health`
3. Verify database: `SELECT * FROM slack_integrations WHERE active = true;`
