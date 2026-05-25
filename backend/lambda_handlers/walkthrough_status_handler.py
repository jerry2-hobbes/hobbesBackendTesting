import json
import asyncio
from typing import Dict, Any
from supabase_utils import supabase_client

async def handle_walkthrough_status_async(walkthrough_id: str) -> Dict[str, Any]:
    """
    Async handler for walkthrough status Lambda function using Supabase
    """
    try:
        # Get walkthrough document from Supabase
        walkthrough = await supabase_client.get_walkthrough(walkthrough_id)
        
        if not walkthrough:
            return {
                "statusCode": 404,
                "body": json.dumps({
                    "error": "Walkthrough not found"
                }),
                "headers": {
                    "Content-Type": "application/json",
                    "Access-Control-Allow-Origin": "*"
                }
            }
        
        # Extract walkthrough data
        response_data = {
            "id": walkthrough_id,
            "status": walkthrough.get("status"),
            "context": walkthrough.get("context"),
            "error": walkthrough.get("error"),
            "updatedAt": walkthrough.get("updatedAt") or walkthrough.get("updated_at")
        }
        
        return {
            "statusCode": 200,
            "body": json.dumps(response_data),
            "headers": {
                "Content-Type": "application/json",
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, Authorization"
            }
        }
        
    except Exception as e:
        print(f"Error in walkthrough status handler: {str(e)}")
        return {
            "statusCode": 500,
            "body": json.dumps({
                "error": "Internal server error",
                "message": str(e)
            }),
            "headers": {
                "Content-Type": "application/json",
                "Access-Control-Allow-Origin": "*"
            }
        }

def lambda_handler(event, context):
    """
    AWS Lambda entry point for walkthrough status handler using Supabase
    """
    try:
        # Extract walkthrough_id from path parameters or event
        walkthrough_id = None
        
        # Check if it's an API Gateway event with path parameters
        if 'pathParameters' in event and event['pathParameters']:
            walkthrough_id = event['pathParameters'].get('walkthrough_id')
        elif 'walkthrough_id' in event:
            walkthrough_id = event['walkthrough_id']
        
        if not walkthrough_id:
            return {
                "statusCode": 400,
                "body": json.dumps({
                    "error": "walkthrough_id is required"
                }),
                "headers": {
                    "Content-Type": "application/json",
                    "Access-Control-Allow-Origin": "*"
                }
            }
        
        # Run the async handler
        return asyncio.run(handle_walkthrough_status_async(walkthrough_id))
        
    except Exception as e:
        print(f"Error in Lambda handler: {str(e)}")
        return {
            "statusCode": 500,
            "body": json.dumps({
                "error": "Internal server error"
            }),
            "headers": {
                "Content-Type": "application/json",
                "Access-Control-Allow-Origin": "*"
            }
        }