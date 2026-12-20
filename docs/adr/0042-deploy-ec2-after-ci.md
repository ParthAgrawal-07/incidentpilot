# ADR-0042: Deploy the tested main commit to EC2

- **Status** Proposed
- **Date** 2026-12-20

## Context

[The Compose deployment](0020-one-vm-docker-compose-deploy.md) uses a local Git checkout
and a VM-only environment file. A manual pull after CI can pick up newer code that has
yet to pass. The existing security group limits SSH to the operator's IP.

## Decision

An optional GitHub Actions workflow follows successful push CI on the repository's
`main` branch. It uses OIDC to request one Systems Manager command on one instance.
The VM fetches the tip under a lock, verifies the tested SHA, fast-forwards its clean
checkout, rebuilds with its configured overlays, and runs the existing smoke test.
The workflow waits for the remote result. [Setup and recovery](../deploy.md#automatic-ec2-deployments)
cover the AWS prerequisites and repository variables.

## Alternatives considered

Direct SSH from hosted runners would require network changes and a deployment key.
A general SSM shell command would give the runner unrestricted command execution.
A custom document limits the input to a commit ID and runs as the deployment user.

## Consequences

The VM needs an SSM instance profile. The deploy user and reviewed main branch remain
trusted because Docker access is privileged. Failed releases attempt application rollback
without reversing migrations. Vercel remains independent, so the API must stay compatible
with the previous frontend during deployment.
