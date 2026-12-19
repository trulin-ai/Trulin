import logging
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.schemas.merkle import (
    MerkleCertificateResponse,
    MerkleLedgerStatusResponse,
    MerkleProofResponse,
    MerkleVerificationRequest,
    MerkleVerificationResponse,
)
from app.services.merkle_service import (
    generate_compliance_certificate,
    generate_merkle_proof,
    get_merkle_status,
    verify_merkle_proof,
)

logger = logging.getLogger(__name__)

from app.api.resource_access import workspace_access, workspace_claim_ids, decision_scope
from app.core.permissions import Permission

router = APIRouter(prefix="/merkle", tags=["Cryptographic Merkle Audit Ledger"])


async def _ledger(
    scope=Depends(workspace_access(Permission.DECISIONS_AUDIT)),
    db: AsyncSession = Depends(get_db),
):
    from sqlalchemy import select
    from app.db.models.decision_evaluation import DecisionEvaluation

    # An inclusion proof cannot silently switch to a different tree.
    visible = await workspace_claim_ids(scope, db)
    rows = (await db.execute(select(
        DecisionEvaluation.audit_token, decision_scope(scope, visible)
    ).where(DecisionEvaluation.organization_id == scope[0])
        .order_by(DecisionEvaluation.created_at.asc()))).all()
    if not rows or not all(token and allowed for token, allowed in rows):
        raise HTTPException(404, "Complete ledger unavailable.")
    return scope[0], [token for token, _ in rows]


@router.get("/status", response_model=MerkleLedgerStatusResponse)
async def get_ledger_status(
    ledger=Depends(_ledger),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve current Merkle Root, batch height, and cryptographic ledger status."""
    return await get_merkle_status(ledger[0], tokens=ledger[1])


@router.get("/proof/{audit_token}", response_model=MerkleProofResponse)
async def get_proof_for_token(
    audit_token: str,
    ledger=Depends(_ledger),
    db: AsyncSession = Depends(get_db),
):
    """Generate a cryptographic Merkle inclusion proof proving that an audit record is permanently sealed."""
    tokens = ledger[1]
    proof = generate_merkle_proof(audit_token, tokens)
    if not proof:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Audit token '{audit_token}' could not be proven in ledger.",
        )
    return proof


@router.post("/verify", response_model=MerkleVerificationResponse)
async def verify_proof_independently(payload: MerkleVerificationRequest):
    """Verifies a Merkle inclusion proof independently using pure SHA-256 math."""
    is_valid, computed_root = verify_merkle_proof(
        payload.audit_token, payload.root_hash, payload.proof_path
    )
    message = (
        "Cryptographic proof verified successfully: Audit record is sealed in the Merkle ledger."
        if is_valid
        else "Verification failed: Computed root hash does not match expected ledger anchor."
    )
    return MerkleVerificationResponse(
        is_valid=is_valid,
        computed_root_hash=computed_root,
        expected_root_hash=payload.root_hash,
        audit_token=payload.audit_token,
        message=message,
    )


@router.get("/certificate/{audit_token}", response_model=MerkleCertificateResponse)
async def get_compliance_certificate(
    audit_token: str,
    ledger=Depends(_ledger),
    db: AsyncSession = Depends(get_db),
):
    """Generates an exportable EU AI Act Article 12 compliance certificate for an audited decision."""
    if audit_token not in ledger[1]:
        raise HTTPException(404, "Certificate unavailable.")
    return await generate_compliance_certificate(audit_token, ledger[0], session=db, tokens=ledger[1])
