import json
import os
import boto3
from hyperspell import Hyperspell
from datetime import datetime, timedelta, timezone
from supabase_utils import supabase_client

def get_hyperspell_api_key():
    try:
        print("Starting SSM parameter retrieval...")
        ssm = boto3.client('ssm', region_name='us-west-2')  # Specify region
        param_name = os.environ.get('HYPERSPELL_API_KEY_PARAM')
        
        if not param_name:
            raise ValueError("HYPERSPELL_API_KEY_PARAM environment variable not set")
        
        print(f"Retrieving parameter: {param_name}")
        response = ssm.get_parameter(Name=param_name, WithDecryption=True)
        print("SSM parameter retrieved successfully")
        return response['Parameter']['Value']
    except Exception as e:
        print(f"Error retrieving SSM parameter: {str(e)}")
        raise

async def handle_scheduled_refresh():
    """Handle scheduled token refresh for all organizations using Supabase"""
    try:
        print("Starting scheduled token refresh...")
        
        # Get Hyperspell API key
        api_key = get_hyperspell_api_key()
        client = Hyperspell(api_key=api_key)
        
        # Query all organizations from Supabase
        print("Fetching organizations from Supabase...")
        organizations = await supabase_client.list_organizations()
        
        refresh_count = 0
        error_count = 0
        skip_count = 0
        
        for org in organizations:
            try:
                org_id = org.get('id')
                
                # Check if organization has Hyperspell configuration
                hyperspell_data = org.get('hyperspell')
                if not hyperspell_data:
                    print(f"Organization {org_id} has no Hyperspell configuration, skipping")
                    skip_count += 1
                    continue
                
                token_expires_at = hyperspell_data.get('tokenExpiresAt')
                if not token_expires_at:
                    print(f"Organization {org_id} has no token expiration, refreshing...")
                    needs_refresh = True
                else:
                    # Parse expiration time
                    expires_at = datetime.fromisoformat(token_expires_at.replace('Z', '+00:00'))
                    now = datetime.now(timezone.utc)
                    time_until_expiry = expires_at - now
                    
                    # Refresh if expires within 15 minutes
                    needs_refresh = time_until_expiry < timedelta(minutes=15)
                    
                    if needs_refresh:
                        print(f"Organization {org_id} token expires in {time_until_expiry.total_seconds()/60:.1f} minutes, refreshing...")
                    else:
                        print(f"Organization {org_id} token still valid for {time_until_expiry.total_seconds()/60:.1f} minutes, skipping")
                        skip_count += 1
                        continue
                
                # Refresh token
                print(f"Refreshing token for organization {org_id}...")
                response = client.auth.user_token(user_id=org_id)
                
                # Update Supabase
                update_data = {
                    'hyperspell': {
                        **hyperspell_data,
                        'userToken': response.token,
                        'tokenExpiresAt': response.expires_at.isoformat(),
                        'lastRefreshedAt': datetime.now(timezone.utc).isoformat()
                    }
                }
                
                success = await supabase_client.update_organization(org_id, update_data)
                if success:
                    refresh_count += 1
                    print(f"Successfully refreshed token for organization {org_id}")
                else:
                    error_count += 1
                    print(f"Failed to update organization {org_id} in Supabase")
                
            except Exception as e:
                error_count += 1
                print(f"Error refreshing token for organization {org.get('id')}: {str(e)}")
                continue
        
        result = {
            "refreshed": refresh_count,
            "errors": error_count,
            "skipped": skip_count,
            "total": refresh_count + error_count + skip_count
        }
        
        print(f"Scheduled refresh completed: {result}")
        return {
            "statusCode": 200,
            "body": json.dumps(result)
        }
        
    except Exception as e:
        print(f"Error in scheduled refresh: {str(e)}")
        return {
            "statusCode": 500,
            "body": json.dumps({"error": str(e)})
        }

def handle_api_request(event):
    """Handle API Gateway request (existing logic)"""
    # CORS headers for all responses
    cors_headers = {
        "Content-Type": "application/json",
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "Content-Type",
        "Access-Control-Allow-Methods": "POST, OPTIONS"
    }
    
    try:
        print(f"Lambda invoked with event: {json.dumps(event)}")
        
        # Handle CORS preflight
        if event.get('httpMethod') == 'OPTIONS':
            return {
                "statusCode": 200,
                "headers": cors_headers
            }
        
        # Check if body exists and is valid JSON
        if not event.get("body"):
            return {
                "statusCode": 400,
                "body": json.dumps({"error": "Missing request body"}),
                "headers": cors_headers
            }
        
        body = json.loads(event["body"])
        user_id = body.get("userId")

        if not user_id:
            return {
                "statusCode": 400,
                "body": json.dumps({"error": "Missing userId"}),
                "headers": cors_headers
            }

        print(f"Processing request for user_id: {user_id}")
        
        # (Optional) Validate identity from event['headers'] / token

        print("Getting Hyperspell API key...")
        api_key = get_hyperspell_api_key()
        
        print("Creating Hyperspell client...")
        client = Hyperspell(api_key=api_key)
        
        print("Calling user_token API...")
        response = client.auth.user_token(user_id=user_id)
        user_token = response.token
        expires_at = response.expires_at
        
        print("Successfully generated token")
        return {
            "statusCode": 200,
            "body": json.dumps({
                "token": user_token,
                "expires_at": expires_at.isoformat()
            }),
            "headers": cors_headers
        }

    except json.JSONDecodeError as e:
        print(f"JSON decode error: {str(e)}")
        return {
            "statusCode": 400,
            "body": json.dumps({"error": "Invalid JSON in request body"}),
            "headers": cors_headers
        }
    except Exception as e:
        print(f"Unexpected error: {str(e)}")
        return {
            "statusCode": 500,
            "body": json.dumps({"error": str(e)}),
            "headers": cors_headers
        }

def lambda_handler(event, context):
    """Main Lambda handler - routes to appropriate function based on event source"""
    
    # Check if this is a scheduled CloudWatch event
    if event.get('source') == 'aws.events' or event.get('detail-type') == 'Scheduled Event':
        print("Detected CloudWatch scheduled event")
        import asyncio
        return asyncio.run(handle_scheduled_refresh())
    
    # Otherwise, handle as API Gateway request
    else:
        print("Detected API Gateway request")
        return handle_api_request(event)