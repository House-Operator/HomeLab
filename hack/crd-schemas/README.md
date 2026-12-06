# Vendored CRD schemas for kubeconform

The `kubernetes` job in [`.github/workflows/pr-validate.yaml`](../../.github/workflows/pr-validate.yaml)
validates every manifest in `k8s/` with `kubeconform` in **strict** mode and
**without** `-ignore-missing-schemas`, so an unknown custom-resource kind is a
hard error rather than a silent skip. Schemas are resolved from, in order:

1. `-schema-location default` — built-in Kubernetes schemas (native kinds).
2. `-schema-location 'hack/crd-schemas/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'` — **this directory**.
3. the [datreeio/CRDs-catalog](https://github.com/datreeio/CRDs-catalog) (community CRD schemas).

`CustomResourceDefinition` is `-skip`ped on purpose: those are upstream vendored
CRD bundles (e.g. the Gateway API CRDs) and the schema ecosystem does not publish
a standalone CRD schema.

## When to add a schema here

Today the catalog + defaults cover every kind used in `k8s/`, so this directory
is empty. If you introduce a custom resource whose kind the catalog lacks, the
check will fail with `could not find schema for <Kind>`. Fix it by vendoring the
schema from that CRD's definition:

```sh
scripts/gen-crd-schemas.sh https://example.com/path/to/crd.yaml
# or from a local file:
scripts/gen-crd-schemas.sh path/to/crd.yaml
```

That writes `<Kind>_<version>.json` here (the layout kubeconform expects). Commit
the generated file(s). Re-run the schema generator when the CRD's version bumps.
