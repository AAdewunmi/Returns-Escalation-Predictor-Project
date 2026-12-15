"""Permission checks for private case-document downloads."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse

from returns.models import EvidenceDocument
from tests.factories import EvidenceDocumentFactory, ReturnCaseFactory, UserFactory


def _add_group(user, group_name: str) -> None:
    """Attach a workflow role to a user."""

    group, _ = Group.objects.get_or_create(name=group_name)
    user.groups.add(group)


def _download_url(document: EvidenceDocument) -> str:
    """Return the protected download route for a document."""

    return reverse(
        "case-document-download",
        kwargs={"case_id": document.return_case_id, "document_id": document.pk},
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("role", "visible_to_customer", "visible_to_merchant", "expected_status"),
    [
        # Ops and admins retain access regardless of participant visibility flags.
        ("ops", False, False, 200),
        ("admin", False, False, 200),
        # Customers and merchants are each limited by their own visibility flag.
        ("customer", True, False, 200),
        ("customer", False, True, 404),
        ("merchant", False, True, 200),
        ("merchant", True, False, 404),
    ],
)
def test_download_enforces_role_and_visibility(
    tmp_path,
    role: str,
    visible_to_customer: bool,
    visible_to_merchant: bool,
    expected_status: int,
) -> None:
    """Enforce each workflow role's visibility rules when returning a file.

    Allowed downloads must return the original bytes as a safe attachment. Hidden
    documents are concealed with a not-found response.
    """

    file_bytes = b"private case evidence"
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        return_case = ReturnCaseFactory()
        document = EvidenceDocumentFactory(
            return_case=return_case,
            original_filename="private-proof.pdf",
            content_type="application/pdf",
            file=SimpleUploadedFile(
                "private-proof.pdf",
                file_bytes,
                content_type="application/pdf",
            ),
            visible_to_customer=visible_to_customer,
            visible_to_merchant=visible_to_merchant,
        )

        if role == "customer":
            actor = return_case.customer.user
        elif role == "merchant":
            actor = return_case.merchant.user
        else:
            actor = UserFactory()
        _add_group(actor, role)

        client = Client()
        client.force_login(actor)
        response = client.get(_download_url(document))

        assert response.status_code == expected_status
        if expected_status == 200:
            assert response["Content-Type"] == "application/octet-stream"
            assert response["Content-Disposition"] == 'attachment; filename="private-proof.pdf"'
            assert response["X-Content-Type-Options"] == "nosniff"
            assert b"".join(response.streaming_content) == file_bytes


@pytest.mark.django_db
def test_anonymous_user_cannot_download_case_document(tmp_path) -> None:
    """Require authentication before looking up or streaming the uploaded file."""

    with override_settings(MEDIA_ROOT=str(tmp_path)):
        document = EvidenceDocumentFactory(
            file=SimpleUploadedFile("private.txt", b"private", content_type="text/plain")
        )

        response = Client().get(_download_url(document))

    assert response.status_code == 302


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["customer", "merchant"])
def test_download_denies_users_not_associated_with_case(tmp_path, role: str) -> None:
    """Return forbidden when a customer or merchant requests another party's file."""

    with override_settings(MEDIA_ROOT=str(tmp_path)):
        return_case = ReturnCaseFactory()
        document = EvidenceDocumentFactory(
            return_case=return_case,
            file=SimpleUploadedFile("private.txt", b"private", content_type="text/plain"),
        )
        other_case = ReturnCaseFactory()
        actor = other_case.customer.user if role == "customer" else other_case.merchant.user
        _add_group(actor, role)

        client = Client()
        client.force_login(actor)
        response = client.get(_download_url(document))

    assert response.status_code == 403


@pytest.mark.django_db
def test_user_without_workflow_role_cannot_download_case_document(tmp_path) -> None:
    """Deny authenticated accounts that have no recognized case-workflow role."""

    with override_settings(MEDIA_ROOT=str(tmp_path)):
        document = EvidenceDocumentFactory(
            file=SimpleUploadedFile("private.txt", b"private", content_type="text/plain")
        )
        client = Client()
        client.force_login(UserFactory())
        response = client.get(_download_url(document))

    assert response.status_code == 403


@pytest.mark.django_db
def test_download_returns_not_found_when_document_has_no_file() -> None:
    """Return not found when metadata exists but the document has no stored binary."""

    return_case = ReturnCaseFactory()
    document = EvidenceDocumentFactory.build(
        return_case=return_case,
        file="",
        file_path="missing.pdf",
    )
    document.save()
    ops_user = UserFactory()
    _add_group(ops_user, "ops")

    client = Client()
    client.force_login(ops_user)
    response = client.get(_download_url(document))

    assert response.status_code == 404
