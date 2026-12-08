# sap-aws-sync

Sync SAP S/4HANA master data (OData V2) into AWS the way production integrations have to:
paging, retries, delta loads, data-quality checks and idempotent writes to S3 and DynamoDB.

**Status: in development.** Built in small steps; checked items exist and are tested.

- [x] OData V2 client: server-side paging, retries with backoff, SAP error bodies
- [x] Delta sync with watermark, data-quality checks, versioned writes
- [x] AWS store: S3 raw archive and DynamoDB conditional writes
- [ ] Command line and offline demo
- [ ] Lambda, Terraform and deployment from GitHub Actions
- [ ] Sales orders as a second entity

```bash
pip install -e ".[dev]"
pytest
```

Why it works the way it does: [docs/DECISIONS.md](docs/DECISIONS.md)

## License

MIT
