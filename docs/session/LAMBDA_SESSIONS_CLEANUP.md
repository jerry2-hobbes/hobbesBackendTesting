# Lambda Sessions Cleanup Handler

This document describes the AWS Lambda function for weekly cleanup of inactive user sessions and related security data.

## Overview

The `sessions_cleanup_handler.py` Lambda function runs on a weekly schedule to maintain database hygiene by:

- ✅ **Marking expired sessions as inactive**
- ✅ **Revoking sessions inactive for 30+ days**
- ✅ **Deleting old sessions completely (90+ days)**
- ✅ **Cleaning up old login attempts (90+ days)**
- ✅ **Cleaning up old lockout records (180+ days)**
- ✅ **Providing detailed cleanup statistics**

## Files

### Core Files
- **`sessions_cleanup_handler.py`** - Main Lambda handler
- **`postgres_utils.py`** - PostgreSQL database utilities for Lambda
- **`sessions_cleanup_requirements.txt`** - Python dependencies

### Handler Functions
```python
lambda_handler(event, context)     # Main Lambda entry point
perform_cleanup()                  # Async cleanup operations
validate_environment()             # Environment validation
```

## Database Operations

### Session Cleanup Operations

#### 1. **Expired Sessions** (`cleanup_expired_sessions`)
```sql
UPDATE user_sessions 
SET is_active = false, revoked_at = NOW()
WHERE expires_at < NOW() AND is_active = true
```

#### 2. **Inactive Sessions** (`cleanup_inactive_sessions`) 
```sql
UPDATE user_sessions 
SET is_active = false, revoked_at = NOW()
WHERE last_activity < (NOW() - INTERVAL '30 days') 
  AND is_active = true
  AND expires_at > NOW()
```

#### 3. **Old Sessions** (`delete_old_sessions`)
```sql
DELETE FROM user_sessions 
WHERE created_at < (NOW() - INTERVAL '90 days')
```

### Security Data Cleanup

#### 4. **Old Login Attempts** (`cleanup_old_login_attempts`)
```sql
DELETE FROM login_attempts 
WHERE attempted_at < (NOW() - INTERVAL '90 days')
```

#### 5. **Old Lockout Records** (`cleanup_old_lockouts`)
```sql
DELETE FROM account_lockouts 
WHERE locked_at < (NOW() - INTERVAL '180 days')
```

## Configuration

### Environment Variables

| Variable | Description | Required | Default |
|----------|-------------|----------|---------|
| `DATABASE_URL` | PostgreSQL connection string | Yes* | - |
| `DATABASE_URL_PARAM` | SSM parameter name for database URL | No | `/hobbes/database-url` |

*Either `DATABASE_URL` or `DATABASE_URL_PARAM` must be configured.

### Lambda Configuration

```yaml
# Lambda Function Configuration
Runtime: python3.11
Memory: 256 MB
Timeout: 5 minutes (300 seconds)
Reserved Concurrency: 1
Architecture: x86_64

# EventBridge Schedule
Schedule: cron(0 2 ? * SUN *)  # Sundays at 2 AM UTC
# Alternative: rate(7 days)
```

### IAM Permissions

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "ssm:GetParameter"
      ],
      "Resource": "arn:aws:ssm:*:*:parameter/hobbes/database-url"
    },
    {
      "Effect": "Allow", 
      "Action": [
        "logs:CreateLogGroup",
        "logs:CreateLogStream", 
        "logs:PutLogEvents"
      ],
      "Resource": "arn:aws:logs:*:*:*"
    }
  ]
}
```

## Dependencies

### Production Dependencies
```txt
asyncpg==0.29.0    # PostgreSQL async adapter
boto3==1.34.0      # AWS SDK for SSM access
```

### Package Size
- **Total**: ~5MB (minimal footprint)
- **Runtime**: Python 3.11 (provided by AWS)

## Deployment

### 1. **Package Creation**
```bash
# Create deployment package
mkdir lambda-package
cd lambda-package

# Install dependencies
pip install -r sessions_cleanup_requirements.txt -t .

# Copy handler files
cp sessions_cleanup_handler.py .
cp postgres_utils.py .

# Create ZIP package
zip -r sessions-cleanup.zip .
```

### 2. **Lambda Deployment**
```bash
# Create Lambda function
aws lambda create-function \
    --function-name sessions-cleanup-handler \
    --runtime python3.11 \
    --role arn:aws:iam::ACCOUNT:role/lambda-execution-role \
    --handler sessions_cleanup_handler.lambda_handler \
    --zip-file fileb://sessions-cleanup.zip \
    --timeout 300 \
    --memory-size 256 \
    --reserved-concurrent-executions 1

# Update function code
aws lambda update-function-code \
    --function-name sessions-cleanup-handler \
    --zip-file fileb://sessions-cleanup.zip
```

### 3. **EventBridge Schedule**
```bash
# Create EventBridge rule
aws events put-rule \
    --name sessions-cleanup-weekly \
    --schedule-expression "cron(0 2 ? * SUN *)" \
    --description "Weekly sessions cleanup"

# Add Lambda target
aws events put-targets \
    --rule sessions-cleanup-weekly \
    --targets "Id"="1","Arn"="arn:aws:lambda:REGION:ACCOUNT:function:sessions-cleanup-handler"

# Add permission for EventBridge to invoke Lambda
aws lambda add-permission \
    --function-name sessions-cleanup-handler \
    --statement-id allow-eventbridge \
    --action lambda:InvokeFunction \
    --principal events.amazonaws.com \
    --source-arn arn:aws:events:REGION:ACCOUNT:rule/sessions-cleanup-weekly
```

## Monitoring

### CloudWatch Metrics

#### Lambda Metrics
- **Invocations**: Should be 1 per week
- **Duration**: Typically 30-120 seconds
- **Errors**: Should be 0
- **Throttles**: Should be 0

#### Custom Metrics (from logs)
- Sessions cleaned per execution
- Database connection health
- Cleanup operation success/failure

### Log Analysis

#### Success Pattern
```
Starting weekly sessions cleanup...
Getting initial session statistics...
Cleaning up expired sessions...
Marked 15 expired sessions as inactive
Cleaning up inactive sessions (30+ days)...
Marked 8 inactive sessions as revoked
Deleting old sessions (90+ days)...
Deleted 45 old sessions
Cleanup summary: {...}
Weekly sessions cleanup completed
```

#### Error Patterns
```
Error cleaning expired sessions: connection timeout
Error in get_session_statistics: permission denied
Critical error during cleanup: database unavailable
```

### Alerts

#### Recommended CloudWatch Alarms
```yaml
# Lambda Errors
SessionsCleanupErrors:
  MetricName: Errors
  Namespace: AWS/Lambda
  Statistic: Sum
  Period: 300
  EvaluationPeriods: 1
  Threshold: 1
  ComparisonOperator: GreaterThanOrEqualToThreshold

# Lambda Duration (should complete in <2 minutes normally)
SessionsCleanupDuration:
  MetricName: Duration  
  Namespace: AWS/Lambda
  Statistic: Average
  Period: 300
  EvaluationPeriods: 1
  Threshold: 180000  # 3 minutes in milliseconds
  ComparisonOperator: GreaterThanThreshold

# Lambda Failures
SessionsCleanupInvocations:
  MetricName: Invocations
  Namespace: AWS/Lambda
  Statistic: Sum
  Period: 604800  # 1 week
  EvaluationPeriods: 1  
  Threshold: 1
  ComparisonOperator: LessThanThreshold
```

## Output Format

### Success Response
```json
{
  "timestamp": "2024-01-07T02:00:15.123Z",
  "cleanup_operations": {
    "expired_sessions_marked_inactive": 15,
    "inactive_sessions_revoked": 8, 
    "old_sessions_deleted": 45,
    "old_login_attempts_deleted": 120,
    "old_lockouts_deleted": 5
  },
  "statistics": {
    "before_cleanup": {
      "total_sessions": 1250,
      "active_sessions": 890,
      "expired_sessions": 15,
      "inactive_sessions": 8
    },
    "after_cleanup": {
      "total_sessions": 1205,
      "active_sessions": 867,
      "expired_sessions": 0,
      "inactive_sessions": 3
    }
  },
  "summary": {
    "total_sessions_processed": 68,
    "sessions_before": 1250,
    "sessions_after": 1205,
    "active_sessions_before": 890,
    "active_sessions_after": 867
  },
  "success": true,
  "errors": []
}
```

### Error Response
```json
{
  "timestamp": "2024-01-07T02:00:15.123Z", 
  "cleanup_operations": {
    "expired_sessions_marked_inactive": 15
  },
  "statistics": {
    "before_cleanup": {...}
  },
  "success": false,
  "errors": [
    "Error cleaning inactive sessions: connection timeout",
    "Error deleting old sessions: permission denied"
  ]
}
```

## Database Impact

### Performance Considerations
- **Execution Time**: 30-120 seconds typically
- **Database Load**: Low (bulk operations with indexes)
- **Connection Usage**: 1-5 connections maximum
- **Lock Duration**: Minimal (row-level locks only)

### Data Retention Policies
| Data Type | Retention Period | Action |
|-----------|------------------|--------|
| Active Sessions | Until expiry | Keep active |
| Expired Sessions | 90 days | Mark inactive, then delete |
| Inactive Sessions | 30 days | Mark as revoked |
| Login Attempts | 90 days | Delete completely |
| Lockout Records | 180 days | Delete completely |

## Security Considerations

### Database Access
- **Connection**: Encrypted in transit (SSL/TLS)
- **Authentication**: PostgreSQL user with limited privileges
- **Network**: VPC private subnets if applicable

### Secrets Management
- **Database URL**: Stored in SSM Parameter Store with encryption
- **IAM Role**: Least privilege access
- **Logging**: No sensitive data in CloudWatch logs

### Operational Security
- **Concurrency**: Limited to 1 to prevent conflicts
- **Timeout**: 5-minute limit to prevent runaway executions
- **Error Handling**: Graceful failure with cleanup

## Troubleshooting

### Common Issues

#### 1. **Database Connection Timeout**
```
Error: asyncpg.exceptions.ServerDisconnectedError: connection was closed
```
**Solution**: Check VPC configuration and security groups

#### 2. **Permission Denied**
```
Error: asyncpg.exceptions.InsufficientPrivilegeError: permission denied for table user_sessions
```
**Solution**: Grant proper database permissions to Lambda user

#### 3. **SSM Parameter Not Found**
```
Error: ParameterNotFound: /hobbes/database-url
```
**Solution**: Create SSM parameter or check parameter name

#### 4. **Lambda Timeout**
```
Task timed out after 300.00 seconds
```
**Solution**: Increase timeout or optimize database queries

### Debugging Steps

1. **Check CloudWatch Logs** for detailed error messages
2. **Verify Database Connectivity** from Lambda VPC
3. **Test Database Permissions** with manual SQL queries
4. **Validate SSM Parameters** exist and are accessible
5. **Monitor Database Performance** during cleanup operations

## Testing

### Local Testing
```bash
# Set environment variables
export DATABASE_URL="postgresql://user:pass@host:5432/db"

# Run locally
python sessions_cleanup_handler.py
```

### Lambda Testing
```bash
# Invoke Lambda function manually
aws lambda invoke \
    --function-name sessions-cleanup-handler \
    --payload '{"source":"test"}' \
    response.json

# Check response
cat response.json
```

### Database Verification
```sql
-- Check cleanup results
SELECT 
    COUNT(*) as total_sessions,
    COUNT(*) FILTER (WHERE is_active = true) as active_sessions,
    COUNT(*) FILTER (WHERE expires_at < NOW() AND is_active = true) as expired_active,
    COUNT(*) FILTER (WHERE last_activity < NOW() - INTERVAL '30 days' AND is_active = true) as inactive_active
FROM user_sessions;

-- Check login attempts cleanup
SELECT 
    COUNT(*) as total_attempts,
    MIN(attempted_at) as oldest_attempt,
    MAX(attempted_at) as newest_attempt
FROM login_attempts;
```

## Future Enhancements

### Potential Improvements
1. **Configurable Retention Periods** via environment variables
2. **Notification Integration** (SNS/Slack) for cleanup reports
3. **Database Metrics Collection** for performance monitoring
4. **Selective Cleanup** based on organization or user criteria
5. **Dry Run Mode** for testing without actual deletion