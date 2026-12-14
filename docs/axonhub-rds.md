# AxonHub request and response storage

AxonHub stores request and response payloads in the private RDS instance
`swh138-axonhub-postgres` in `eu-central-1`. The instance runs PostgreSQL 16.15
on `db.t4g.small` with 300 GiB of encrypted gp3 storage, storage autoscaling up
to 1000 GiB, seven-day backups, deletion protection and private subnets in the
existing AxonHub VPC. Its security group accepts PostgreSQL traffic from the
AxonHub EC2 security group.

The AxonHub data storage `RDS swh138-axonhub-postgres` is the default data
storage. It connects with an `sslmode=require` DSN to database
`axonhub_storage` and keeps each payload under its object key in table
`data_storage_objects`. Payloads of requests that used the earlier S3 backend
remain readable through that backend. Credentials remain in the operator
credential store and never enter this repository.

The AxonHub image `swarmharm/axonhub:unstable-20261214-d12658dd5a77-pgstorage`
adds external PostgreSQL support for `database` data storages to the upstream
nightly image `looplj/axonhub:unstable-20261214`. AxonHub serves on
`127.0.0.1:8090` behind the existing Cloudflare Tunnel; request metadata stays
in the local PostgreSQL database of the AxonHub host.

The maintained local SwarmHarm study still runs without AWS resources. This
document covers the separate production AxonHub persistence deployment.
