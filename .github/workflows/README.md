# CI/CD Pipeline Documentation

## Overview

This repository uses GitHub Actions for automated CI/CD with the following workflow:

1. **Development**: Automatic deployment on push to `develop` or `main` branches
2. **Production**: Manual approval required with blue-green deployment

## Workflows

### 🚀 Deploy to Dev (`deploy-dev.yml`)

- **Trigger**: Push to `develop` or `main` branches (when backend files change)
- **Process**: 
  - Builds Docker image
  - Pushes to ECR (trysyra-backend-sandbox)
  - Updates ECS service
- **No approval required**

### 🏭 Deploy to Production (`deploy-prod.yml`)

- **Trigger**: Manual workflow dispatch
- **Process**:
  - Builds and pushes to production ECR in us-west-2
  - Requires environment approval
  - Deploys to all production regions simultaneously:
    - US (us-west-2)
    - EU (eu-west-1)
    - Asia (ap-southeast-1)
  - Blue-green deployment support (when enabled in CDK)
  
## Setup Requirements

### 1. AWS OIDC Provider

Run the setup workflow or manually create:

```bash
# Create OIDC provider
aws iam create-open-id-connect-provider \
  --url https://token.actions.githubusercontent.com \
  --client-id-list sts.amazonaws.com \
  --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1
```

### 2. IAM Role

Create a role with trust policy allowing GitHub Actions to assume it.

### 3. GitHub Secrets

Required secrets:
- `AWS_ROLE_TO_ASSUME`: ARN of the IAM role for GitHub Actions

### 4. GitHub Environments

Configure these environments in repository settings:
- `development` - No protection rules
- `production` - Requires reviewers (deploys to all regions)

## Usage

### Deploy to Dev
Simply push your changes:
```bash
git push origin develop
```

### Deploy to Production
1. Go to Actions tab in GitHub
2. Select "Deploy to Production" workflow
3. Click "Run workflow"
4. Review and approve in the environment protection
5. Deployment runs simultaneously to all regions

## Blue-Green Deployment (Coming Soon)

The production deployment will be enhanced with AWS CodeDeploy for:
- Zero-downtime deployments
- Automatic rollback on failures
- Traffic validation before switching
- One-click rollback capability

## Monitoring

- **GitHub Actions**: See workflow runs in Actions tab
- **AWS Console**: 
  - ECS for service status
  - CloudWatch for logs
  - CodeDeploy for deployment status (future)