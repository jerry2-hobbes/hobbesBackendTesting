import json
from hyperspell import Hyperspell

def lambda_handler(event, context):
    """
    Web crawler handler
    This handler is already compatible with Supabase migration as it only uses Hyperspell
    """
    # CORS headers for all responses
    cors_headers = {
        "Content-Type": "application/json",
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "Content-Type, Authorization",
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
        
        # Get user_token from Authorization header
        headers = event.get('headers', {})
        authorization = headers.get('Authorization') or headers.get('authorization')
        
        if not authorization:
            return {
                "statusCode": 401,
                "body": json.dumps({"error": "Missing Authorization header"}),
                "headers": cors_headers
            }
        
        user_token = authorization.replace('Bearer ', '') if authorization.startswith('Bearer ') else authorization
        
        # Get URL, max_depth, and limit from query parameters
        query_params = event.get('queryStringParameters') or {}
        url = query_params.get('url')
        max_depth = query_params.get('max_depth', '2')  # Default to 2 if not provided
        limit = query_params.get('limit', '20')  # Default to 20 if not provided
        
        if not url:
            return {
                "statusCode": 400,
                "body": json.dumps({"error": "Missing url query parameter"}),
                "headers": cors_headers
            }
        
        # Convert max_depth to integer and validate range
        try:
            max_depth = int(max_depth)
            if max_depth < 0 or max_depth > 5:
                max_depth = 2  # Reset to default if out of range
        except ValueError:
            max_depth = 2  # Default if not a valid integer
        
        # Convert limit to integer and validate range
        try:
            limit = int(limit)
            if limit < 1 or limit > 100:
                limit = 20  # Reset to default if out of range
        except ValueError:
            limit = 20  # Default if not a valid integer
        
        print(f"Processing web crawler request for URL: {url} with max_depth: {max_depth} and limit: {limit}")
        
        print("Creating Hyperspell client with user_token as API key...")
        client = Hyperspell(api_key=user_token)
        
        print("Calling web crawler API with max_depth and limit...")
        response = client.integrations.web_crawler.index(url=url, max_depth=max_depth, limit=limit)
        
        print("Successfully initiated web crawl")
        return {
            "statusCode": 200,
            "body": json.dumps({
                "source": "web_crawler",
                "resource_id": response.resource_id,
                "status": response.status
            }),
            "headers": cors_headers
        }

    except Exception as e:
        print(f"Unexpected error: {str(e)}")
        return {
            "statusCode": 500,
            "body": json.dumps({"error": str(e)}),
            "headers": cors_headers
        }