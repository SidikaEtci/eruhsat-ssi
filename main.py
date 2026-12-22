"""
Konya E-License System — CLI application.
"""
import json
from pathlib import Path

from services.issuer import LicenseIssuer
import config


def print_menu():
    print("\n" + "=" * 60)
    print(f"  {config.APP_NAME.upper()} — CLI")
    print("=" * 60)
    print("\n1. Issue new license")
    print("2. Verify license")
    print("3. Get license info")
    print("4. Exit")
    print("\n" + "=" * 60)


def issue_license_interactive(issuer: LicenseIssuer):
    print(f"\n  ISSUE NEW LICENSE — {config.CITY_NAME}")
    print("-" * 60)

    example = config.LICENSE_ID_EXAMPLE
    license_data = {
        "license_id": input(f"License ID (e.g. {example}): ").strip(),
        "license_type": input("License Type (e.g. Restaurant): ").strip(),
        "owner_name": input("Owner Name: ").strip(),
        "business_name": input("Business Name: ").strip(),
        "address": input("Address: ").strip(),
        "citizen_id": input("National ID: ").strip(),
        "holder_id": input("Owner's Wallet Address (0x...): ").strip(),
        "region": input(f"District ({', '.join(config.DISTRICTS[:3])}...): ").strip(),
        "issue_date": input("Issue Date (YYYY-MM-DD): ").strip(),
        "expiry_date": input("Expiry Date (YYYY-MM-DD): ").strip(),
    }

    pdf_path = input("PDF Path: ").strip()
    if not Path(pdf_path).is_file():
        print(f"   PDF file not found: {pdf_path}")
        return

    try:
        result = issuer.issue_license(license_data, pdf_path)
        print(f"\n   License issued: {result['license_id']}")
        if result.get("ipfs_hash"):
            print(f"  IPFS: {result['ipfs_hash']}")
    except Exception as exc:
        print(f"\n   Error: {exc}")


def verify_license_interactive(issuer: LicenseIssuer):
    print(f"\n  VERIFY LICENSE")
    print("-" * 60)
    license_id = input("Enter License ID: ").strip()
    info = issuer.get_license_info(license_id)

    if not info:
        print(f"\n   License not found: {license_id}")
        return

    print("\n   LICENSE FOUND")
    for key in (
        "license_id", "license_type", "owner_name", "business_name",
        "region", "issue_date", "expiry_date", "authority",
    ):
        print(f"   {key}: {info.get(key)}")


def main():
    print(f"\n  Starting {config.APP_NAME} (CLI)...")
    try:
        issuer = LicenseIssuer()
    except Exception as exc:
        print(f"   Failed to initialize: {exc}")
        return

    while True:
        print_menu()
        choice = input("\nSelect option (1-4): ").strip()

        if choice == "1":
            issue_license_interactive(issuer)
        elif choice == "2":
            verify_license_interactive(issuer)
        elif choice == "3":
            license_id = input("Enter License ID: ").strip()
            info = issuer.get_license_info(license_id)
            if info:
                print(json.dumps(info, indent=2, ensure_ascii=False))
            else:
                print("   License not found")
        elif choice == "4":
            print("\n  Goodbye!")
            break
        else:
            print("   Invalid option")

        input("\nPress Enter to continue...")


if __name__ == "__main__":
    main()
