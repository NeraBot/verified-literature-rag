# Managed GROBID Windows sidecar

Status: **lifecycle and package contract implemented; official 0.9.0 Windows
candidate failed closed and is not packaged**

The Windows application uses GROBID as an isolated loopback service. It does
not embed the Java API into the Python process and does not require Docker for
the intended end-user installation.

## Runtime layout

A distributable sidecar has this private layout:

```text
runtime/grobid/
  sidecar-manifest.json
  jre/
    bin/java.exe
  grobid-home/
    config/grobid.yaml
    models/
    ...
  grobid-service/
    bin/grobid-service.bat
    lib/
    ...
```

The application searches an explicitly configured
`VRAG_GROBID_SIDECAR_DIR`, then `runtime/grobid` beside the frozen launcher,
then the application data runtime directory. Managed startup is permitted only
for the configured loopback GROBID URL.

## Fail-closed manifest

`sidecar-manifest.json` must declare:

- format `verified-rag-grobid-sidecar-v1`;
- GROBID version and source revision;
- platform `windows-x64`;
- accuracy contract
  `grobid-0.9.0-full-certified-local-service`;
- a non-empty parser-fidelity certification ID;
- the service entrypoint, private Java home and GROBID home; and
- SHA-256 values for the critical entrypoint, Java runtime and parser
  configuration.

The application rejects missing, modified, uncertified, wrong-version,
wrong-platform, or path-escaping payloads. It verifies `/api/isalive` and
`/api/version` before marking the parser ready. A compatible service that was
already running is classified as external and is never stopped by the
application. Only a child process started by the current application instance
is terminated during shutdown.

Logs are written under the private application data directory and rotate at
the configured size. The JVM receives a bounded heap through
`VRAG_GROBID_SIDECAR_MEMORY_MB`.

## Staging a certified payload

Prepare a source directory containing the exact `jre`, `grobid-home`, and
standalone `grobid-service` distributions that passed parser-fidelity
validation. Then run:

```powershell
./packaging/windows/stage_grobid_sidecar.ps1 `
  -SourceDirectory C:\vrag-build\grobid-source `
  -OutputDirectory C:\vrag-build\grobid-certified `
  -Revision 0.9.0 `
  -CertificationId <recorded-certification-id>
```

The staging command refuses to overwrite an existing destination or produce a
manifest without a certification ID. To include that exact payload in a
portable build:

```powershell
./packaging/windows/build_launcher.ps1 `
  -GrobidSidecarDirectory C:\vrag-build\grobid-certified
```

The launcher build rejects a sidecar whose version, platform, accuracy
contract or certification state does not match the application contract.

## Remaining promotion gates

Before the sidecar can be included for alpha users:

1. assemble a reproducible Windows GROBID 0.9.0 full-accuracy distribution and
   private Java 21 runtime;
2. record upstream source, model, runtime, native-library and license
   inventories;
3. run the locked parser suite and five-paper human-gold comparison against
   the currently certified service;
4. validate CPU and supported NVIDIA behavior, memory limits, interrupted
   parsing, restart and recovery;
5. retain the exact payload hashes and certification report; and
6. package it through the signed Windows installer milestone.

Until these gates pass, the lifecycle implementation remains dormant unless a
certified sidecar is explicitly supplied. No CRF-only or otherwise degraded
parser is selected automatically.

## 2026-07-30 official Windows candidate result

The bounded packaging exercise used:

- GROBID tag `0.9.0`, source commit
  `b2251cb54cd7f9737b9e2e53b00d893417d83a75`;
- Eclipse Temurin `21.0.12+8` Windows x64, archive SHA-256
  `9ba963ee2371874a74185d18bc7bb2ab9407df7683300855ed7606e0662321d0`;
- the official GROBID home, service, models, Wapiti library, and Windows
  `pdfalto` payload; and
- only the minimal audited platform guards needed to build and launch the
  unsupported upstream Windows target.

The service started locally, loaded its native Wapiti library, and returned
the required version and revision. It could not complete the first locked
paper. GROBID 0.9.0's bundled Windows `pdfalto` rejects service arguments used
by the same 0.9.0 Java code, including `-noLineNumbers` and
`-onlyGraphsCoord`, and returned `PDFALTO_CONVERSION_FAILURE`.

The fail-closed report is
[`release-validation/grobid-windows-native-parity-0.9.0.json`](release-validation/grobid-windows-native-parity-0.9.0.json).
It records intact fixed gold and source hashes, version/revision success, zero
completed papers, zero off-device requests, and failed canonical/application
payload gates. No certification manifest was created and the candidate was
not placed in the installer.

This is an upstream native-runtime blocker, not a parser-quality result. The
supported choices remain: obtain a genuinely compatible full Windows build,
retain a separately managed full service, or make a separately reviewed
parser architecture decision. The release process must not relabel the
CRF-only proof as full fidelity.
