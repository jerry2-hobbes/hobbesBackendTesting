# CI/CD Pipeline Setup Guide

## Overview

This guide walks you through setting up a complete CI/CD pipeline with blue-green deployment for your ECS-based application.

## Architecture

```
GitHub Push → GitHub Actions → Build Docker → Push to ECR → Deploy to ECS
                                                  ↓
                                            Dev: Automatic
                                            Prod: Manual Approval → Blue-Green
```

## Prerequisites

- AWS CLI configured with appropriate permissions
- GitHub repository with admin access
- Docker installed locally

## Setup Steps

### 1. AWS Infrastructure Setup

Run the setup script to create necessary AWS resources:

```bash
cd /Users/arjunathreya/Projects/work/OnboardingDemo
./scripts/setup-aws-cicd.sh
```

This creates:
- GitHub OIDC provider
- IAM role for GitHub Actions
- ECR repositories in all regions

### 2. GitHub Configuration

#### Add Repository Secret

1. Go to Settings → Secrets and variables → Actions
2. Add new repository secret:
   - Name: `AWS_ROLE_TO_ASSUME`
   - Value: `arn:aws:iam::YOUR_ACCOUNT_ID:role/GitHubActions-OnboardingDemo-Role`

#### Configure Environments

1. Go to Settings → Environments
2. Create the following environments:

**development**
- No protection rules
- Used for automatic dev deployments

**production**
- Required reviewers: Add team members who can approve
- Wait timer: Optional (e.g., 5 minutes)
- Deployment branches: Restrict to `main`
- Deploys to all regions (us-west-2, eu-west-1, ap-southeast-1)

### 3. Update CDK for Blue-Green Support

To enable blue-green deployments, update your CDK stack:

```typescript
// In your CDK stack file
import { ECSEnhancedResources } from './ecs-enhanced';

// For production environments
const ecsResources = new ECSEnhancedResources(this, 'ECSResources', {
  // ... other props
  enableBlueGreen: true, // Enable for production
});
```

Deploy the updated CDK:
```bash
cd /Users/arjunathreya/Projects/work/SyraServiceCDK
yarn cdk deploy trysyra-backend-us-Stack --require-approval never
```

### 4. Testing the Pipeline

#### Test Dev Deployment
```bash
cd /Users/arjunathreya/Projects/work/OnboardingDemo
git checkout -b test-deployment
echo "# Test" >> backend/README.md
git add .
git commit -m "Test CI/CD pipeline"
git push origin test-deployment
```

Watch the deployment in GitHub Actions tab.

#### Test Production Deployment

1. Go to Actions tab
2. Select "Deploy to Production" workflow
3. Click "Run workflow"
4. Wait for approval request
5. Review and approve in GitHub
6. Watch deployment progress to all regions

## Deployment Workflows

### Development Workflow

```yaml
Push to develop/main → Build → Deploy to Dev → Done
```

- Automatic on push
- No approval needed
- Uses `trysyra-backend-sandbox` ECR repo

### Production Workflow

```yaml
Manual Trigger → Build → Wait for Approval → Deploy to All Regions → Monitor
                            ↓                        ↓
                    GitHub Environment UI     (us-west-2, eu-west-1, ap-southeast-1)
```

- Manual trigger only
- Single approval for all regions
- Parallel deployment to all regions
- Blue-green deployment support (when enabled)
- Uses `trysyra-backend` ECR repo in us-west-2

## Monitoring

### GitHub Actions
- Build logs
- Deployment status
- Approval history

### AWS Console
- **ECS Service**: Task status, logs
- **CodeDeploy**: Deployment progress (if blue-green enabled)
- **CloudWatch**: Application logs, metrics
- **Target Groups**: Health check status

## Rollback Procedures

### Development
```bash
# Force redeploy previous version
aws ecs update-service \
  --cluster trysyra-backend-dev-Cluster \
  --service trysyra-backend-dev-SyraService \
  --force-new-deployment
```

### Production (Blue-Green)
1. Go to AWS CodeDeploy console
2. Find the deployment
3. Click "Stop and roll back"

Or use AWS CLI:
```bash
aws deploy stop-deployment \
  --deployment-id d-XXXXXXXXX \
  --auto-rollback-enabled
```

## Troubleshooting

### Common Issues

1. **Permission Denied**
   - Check IAM role trust policy
   - Verify GitHub OIDC thumbprint

2. **ECR Push Failed**
   - Ensure ECR repository exists
   - Check IAM permissions

3. **Deployment Stuck**
   - Check ECS task logs
   - Verify health check endpoint
   - Review security group rules

### Debug Commands

```bash
# Check ECS service events
aws ecs describe-services \
  --cluster CLUSTER_NAME \
  --services SERVICE_NAME

# View task logs
aws logs tail /aws/ecs/CLUSTER_NAME --follow

# Check deployment status
aws deploy get-deployment --deployment-id d-XXXXXXXXX
```

## Best Practices

1. **Always test in dev first**
2. **Use semantic versioning for releases**
3. **Monitor deployments actively**
4. **Keep rollback procedures documented**
5. **Regular backup of critical configurations**

## Next Steps

1. Set up deployment notifications (Slack/Email)
2. Add automated testing in pipeline
3. Implement canary deployments
4. Create custom CloudWatch dashboards