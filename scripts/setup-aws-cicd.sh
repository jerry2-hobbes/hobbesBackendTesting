#!/bin/bash

# AWS CI/CD Setup Script for OnboardingDemo
set -e

echo "🚀 AWS CI/CD Setup Script"
echo "========================"

# Get AWS account ID
AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
GITHUB_ORG="getsyra"  # Replace with your GitHub organization
GITHUB_REPO="OnboardingDemo"

echo "AWS Account ID: $AWS_ACCOUNT_ID"
echo ""

# Function to create OIDC provider
create_oidc_provider() {
    echo "📌 Creating GitHub OIDC Provider..."
    
    # Check if OIDC provider already exists
    if aws iam get-open-id-connect-provider --open-id-connect-provider-arn "arn:aws:iam::${AWS_ACCOUNT_ID}:oidc-provider/token.actions.githubusercontent.com" 2>/dev/null; then
        echo "OIDC provider already exists"
    else
        aws iam create-open-id-connect-provider \
            --url https://token.actions.githubusercontent.com \
            --client-id-list sts.amazonaws.com \
            --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1 \
            --tags Key=Name,Value=GitHubActions Key=Purpose,Value=CICD
        echo "✅ OIDC provider created"
    fi
}

# Function to create IAM role
create_iam_role() {
    echo ""
    echo "👤 Creating IAM Role for GitHub Actions..."
    
    # Create trust policy
    cat > trust-policy.json << EOF
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Principal": {
                "Federated": "arn:aws:iam::${AWS_ACCOUNT_ID}:oidc-provider/token.actions.githubusercontent.com"
            },
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Condition": {
                "StringEquals": {
                    "token.actions.githubusercontent.com:aud": "sts.amazonaws.com"
                },
                "StringLike": {
                    "token.actions.githubusercontent.com:sub": "repo:${GITHUB_ORG}/${GITHUB_REPO}:*"
                }
            }
        }
    ]
}
EOF

    ROLE_NAME="GitHubActions-OnboardingDemo-Role"
    
    # Create role
    if aws iam get-role --role-name $ROLE_NAME 2>/dev/null; then
        echo "Role already exists, updating trust policy..."
        aws iam update-assume-role-policy --role-name $ROLE_NAME --policy-document file://trust-policy.json
    else
        aws iam create-role --role-name $ROLE_NAME --assume-role-policy-document file://trust-policy.json
        echo "✅ Role created"
    fi
    
    # Attach required policies
    echo "Attaching policies..."
    aws iam attach-role-policy --role-name $ROLE_NAME --policy-arn arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryPowerUser
    aws iam attach-role-policy --role-name $ROLE_NAME --policy-arn arn:aws:iam::aws:policy/AmazonECS_FullAccess
    
    # Create custom policy for additional permissions
    cat > custom-policy.json << EOF
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": [
                "codedeploy:*",
                "ecs:DescribeTaskDefinition",
                "ecs:RegisterTaskDefinition",
                "iam:PassRole",
                "logs:CreateLogGroup",
                "logs:CreateLogStream",
                "logs:PutLogEvents"
            ],
            "Resource": "*"
        }
    ]
}
EOF

    aws iam put-role-policy --role-name $ROLE_NAME --policy-name CustomDeploymentPolicy --policy-document file://custom-policy.json
    
    # Clean up temporary files
    rm trust-policy.json custom-policy.json
    
    echo "✅ Policies attached"
    echo ""
    echo "Role ARN: arn:aws:iam::${AWS_ACCOUNT_ID}:role/${ROLE_NAME}"
}

# Function to create ECR repositories if they don't exist
create_ecr_repos() {
    echo ""
    echo "📦 Creating ECR Repositories in us-west-2..."
    
    REGION="us-west-2"
    REPOS=("trysyra-backend" "trysyra-backend-sandbox")
    
    for repo in "${REPOS[@]}"; do
        if aws ecr describe-repositories --repository-names $repo --region $REGION 2>/dev/null; then
            echo "  Repository $repo already exists"
        else
            aws ecr create-repository --repository-name $repo --region $REGION
            echo "  ✅ Created repository $repo"
        fi
    done
}

# Main execution
echo "Starting setup..."
echo ""

create_oidc_provider
create_iam_role
create_ecr_repos

echo ""
echo "🎉 Setup Complete!"
echo "=================="
echo ""
echo "Next steps:"
echo "1. Update GITHUB_ORG in this script with your actual GitHub organization"
echo "2. Add the following secret to your GitHub repository:"
echo "   Name: AWS_ROLE_TO_ASSUME"
echo "   Value: arn:aws:iam::${AWS_ACCOUNT_ID}:role/GitHubActions-OnboardingDemo-Role"
echo ""
echo "3. Configure GitHub environments in repository settings:"
echo "   - development (no protection)"
echo "   - production-us (requires approval)"
echo "   - production-eu (requires approval)"
echo "   - production-asia (requires approval)"
echo ""
echo "4. To enable blue-green deployments, update your CDK stacks to use the enhanced ECS resources"
echo ""
