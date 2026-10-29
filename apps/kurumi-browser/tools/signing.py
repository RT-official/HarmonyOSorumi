from __future__ import annotations

import json
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

from toolchain import TOOLCHAIN_ROOT, Toolchain


BUNDLE_NAME = "io.github.keowu.kurumibrowser"
KEYSTORE_PASSWORD = "123456"
APPLICATION_ALIAS = "openharmony application release"
APPLICATION_CA_ALIAS = "openharmony application ca"
ROOT_CA_ALIAS = "openharmony application root ca"
PROFILE_ALIAS = "openharmony application profile release"
SIGNING_ROOT = TOOLCHAIN_ROOT / "signing"


def _sdk_signing_tools(toolchain: Toolchain) -> Path:
    command_line_tools = toolchain.hvigorw.parent.parent
    signing_tools = command_line_tools / "sdk" / "default" / "openharmony" / "toolchains" / "lib"

    required = (
        "OpenHarmony.p12",
        "OpenHarmonyProfileRelease.pem",
        "UnsgnedReleasedProfileTemplate.json",
        "hap-sign-tool.jar",
    )
    missing = [name for name in required if not (signing_tools / name).is_file()]
    if missing:
        raise RuntimeError(f"SDK signing tools are incomplete: {', '.join(missing)}")
    return signing_tools


def _run(command: list[str], environment: dict[str, str]) -> None:
    result = subprocess.run(
        command,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=environment,
    )
    if result.returncode != 0:
        details = result.stdout.strip() or f"exit code {result.returncode}"
        raise RuntimeError(details)


def sign_hap(source: Path, destination: Path, toolchain: Toolchain) -> Path:
    if toolchain.java is None:
        raise RuntimeError("the project-local JDK is required for HAP signing")

    signing_tools = _sdk_signing_tools(toolchain)
    environment = toolchain.environment()
    java = toolchain.java
    keytool = java.with_name("keytool")
    keystore = signing_tools / "OpenHarmony.p12"
    sign_tool = signing_tools / "hap-sign-tool.jar"
    profile_certificate = signing_tools / "OpenHarmonyProfileRelease.pem"
    template = signing_tools / "UnsgnedReleasedProfileTemplate.json"

    SIGNING_ROOT.mkdir(parents=True, exist_ok=True)
    root_ca_certificate = SIGNING_ROOT / "application-root-ca.cer"
    application_ca_certificate = SIGNING_ROOT / "application-ca.cer"
    application_certificate = SIGNING_ROOT / "application-release-chain.cer"
    unsigned_profile = SIGNING_ROOT / "kurumi-profile.json"
    signed_profile = SIGNING_ROOT / "kurumi-profile.p7b"
    verification_certificate = SIGNING_ROOT / "verified-certificate.cer"
    verification_profile = SIGNING_ROOT / "verified-profile.p7b"

    for generated in (
        root_ca_certificate,
        application_ca_certificate,
        application_certificate,
        unsigned_profile,
        signed_profile,
        destination,
        verification_certificate,
        verification_profile,
    ):
        generated.unlink(missing_ok=True)

    for alias, certificate in (
        (ROOT_CA_ALIAS, root_ca_certificate),
        (APPLICATION_CA_ALIAS, application_ca_certificate),
    ):
        _run(
            [
                str(keytool),
                "-exportcert",
                "-noprompt",
                "-rfc",
                "-alias",
                alias,
                "-keystore",
                str(keystore),
                "-storepass",
                KEYSTORE_PASSWORD,
                "-file",
                str(certificate),
            ],
            environment,
        )

    _run(
        [
            str(java),
            "-jar",
            str(sign_tool),
            "generate-app-cert",
            "-keyAlias",
            APPLICATION_ALIAS,
            "-keyPwd",
            KEYSTORE_PASSWORD,
            "-issuer",
            "C=CN,O=OpenHarmony,OU=OpenHarmony Team,CN=OpenHarmony Application CA",
            "-issuerKeyAlias",
            APPLICATION_CA_ALIAS,
            "-issuerKeyPwd",
            KEYSTORE_PASSWORD,
            "-subject",
            "C=CN,O=Keowu,OU=HarmonyOS Emulator,CN=Kurumi Browser",
            "-validity",
            "8000",
            "-signAlg",
            "SHA256withECDSA",
            "-rootCaCertFile",
            str(root_ca_certificate),
            "-subCaCertFile",
            str(application_ca_certificate),
            "-keystoreFile",
            str(keystore),
            "-keystorePwd",
            KEYSTORE_PASSWORD,
            "-outForm",
            "certChain",
            "-outFile",
            str(application_certificate),
        ],
        environment,
    )

    certificates = [
        f"{block.strip()}\n-----END CERTIFICATE-----\n"
        for block in application_certificate.read_text(encoding="utf-8").split("-----END CERTIFICATE-----")
        if "-----BEGIN CERTIFICATE-----" in block
    ]
    if not certificates:
        raise RuntimeError("the generated application certificate chain is empty")

    profile = json.loads(template.read_text(encoding="utf-8"))
    profile["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, BUNDLE_NAME))
    profile["validity"] = {
        "not-before": int(datetime.now(timezone.utc).timestamp()) - 3600,
        "not-after": int(datetime(2049, 12, 30, tzinfo=timezone.utc).timestamp()),
    }
    bundle_info = profile["bundle-info"]
    bundle_info["bundle-name"] = BUNDLE_NAME
    bundle_info["distribution-certificate"] = certificates[-1]
    unsigned_profile.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")

    _run(
        [
            str(java),
            "-jar",
            str(sign_tool),
            "sign-profile",
            "-mode",
            "localSign",
            "-keyAlias",
            PROFILE_ALIAS,
            "-keyPwd",
            KEYSTORE_PASSWORD,
            "-profileCertFile",
            str(profile_certificate),
            "-inFile",
            str(unsigned_profile),
            "-signAlg",
            "SHA256withECDSA",
            "-keystoreFile",
            str(keystore),
            "-keystorePwd",
            KEYSTORE_PASSWORD,
            "-outFile",
            str(signed_profile),
        ],
        environment,
    )

    _run(
        [
            str(java),
            "-jar",
            str(sign_tool),
            "sign-app",
            "-mode",
            "localSign",
            "-keyAlias",
            APPLICATION_ALIAS,
            "-keyPwd",
            KEYSTORE_PASSWORD,
            "-appCertFile",
            str(application_certificate),
            "-profileFile",
            str(signed_profile),
            "-inFile",
            str(source),
            "-signAlg",
            "SHA256withECDSA",
            "-keystoreFile",
            str(keystore),
            "-keystorePwd",
            KEYSTORE_PASSWORD,
            "-outFile",
            str(destination),
            "-compatibleVersion",
            "18",
            "-signCode",
            "1",
        ],
        environment,
    )

    _run(
        [
            str(java),
            "-jar",
            str(sign_tool),
            "verify-app",
            "-inFile",
            str(destination),
            "-outCertChain",
            str(verification_certificate),
            "-outProfile",
            str(verification_profile),
        ],
        environment,
    )
    return destination
