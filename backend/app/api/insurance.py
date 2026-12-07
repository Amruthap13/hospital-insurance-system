"""Phase 4 insurance configuration, applications, and deterministic eligibility APIs."""

from __future__ import annotations

from datetime import date, datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.auth import require_roles
from app.db.models import (
    Admission, AdmissionStatus, ApplicationStatus, Document, DocumentRequirement,
    EligibilityCheck, EligibilityStatus, InsuranceApplication, InsuranceApplicationHistory, InsurancePackage,
    InsuranceProvider, InsuranceScheme, Patient, PolicyRule, PolicyVersion,
    User, UserRole,
)
from app.db.session import get_db
from app.services.eligibility import evaluate_application_eligibility
from app.services.simulated_insurer import insurer_summary
from app.schemas import (
    EligibilityResponse, InsuranceApplicationCreateRequest, InsuranceApplicationResponse,
    InsuranceApplicationStatusRequest, InsurancePackageCreateRequest,
    InsurancePackageResponse, InsurancePackageUpdateRequest, InsuranceProviderCreateRequest,
    InsuranceProviderResponse, InsuranceProviderUpdateRequest, InsuranceSchemeCreateRequest,
    InsuranceSchemeResponse, InsuranceSchemeUpdateRequest, PolicyVersionCreateRequest,
    PolicyVersionResponse,
)

router = APIRouter(prefix="/insurance", tags=["insurance management"])


def _provider(db: Session, provider_id: UUID) -> InsuranceProvider:
    provider = db.get(InsuranceProvider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Insurance provider not found")
    return provider


def _scheme(db: Session, scheme_id: UUID) -> InsuranceScheme:
    scheme = db.get(InsuranceScheme, scheme_id)
    if scheme is None:
        raise HTTPException(status_code=404, detail="Insurance scheme not found")
    return scheme


def _package(db: Session, package_id: UUID) -> InsurancePackage:
    package = db.get(InsurancePackage, package_id)
    if package is None:
        raise HTTPException(status_code=404, detail="Insurance package not found")
    return package


def _patient(db: Session, patient_id: UUID) -> Patient:
    patient = db.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient


def _scheme_response(scheme: InsuranceScheme) -> InsuranceSchemeResponse:
    return InsuranceSchemeResponse(
        id=scheme.id, provider_id=scheme.provider_id, name=scheme.name, code=scheme.code,
        description=scheme.description, eligibility_conditions=scheme.eligibility_conditions or {},
        applicable_policies=scheme.applicable_policies, is_active=scheme.is_active,
        provider_name=scheme.provider.name if scheme.provider else None,
    )


def _package_response(package: InsurancePackage) -> InsurancePackageResponse:
    scheme = package.scheme
    return InsurancePackageResponse(
        id=package.id, scheme_id=package.scheme_id, name=package.name, code=package.code,
        coverage_limit=package.coverage_limit, benefits=package.benefits or [],
        waiting_period_days=package.waiting_period_days,
        exclusions=package.exclusions or [], applicable_conditions=package.applicable_conditions or {},
        is_active=package.is_active, is_simulated=package.is_simulated, scheme_name=scheme.name if scheme else None,
        provider_name=scheme.provider.name if scheme and scheme.provider else None,
    )


def _policy_response(policy: PolicyVersion) -> PolicyVersionResponse:
    return PolicyVersionResponse(
        id=policy.id, package_id=policy.package_id, version_number=policy.version_number,
        effective_from=policy.effective_from, effective_to=policy.effective_to,
        policy_details=policy.policy_details or {},
        rules=[{"id": rule.id, "code": rule.code, "description": rule.description, "rule_type": rule.rule_type, "rule_value": rule.rule_value or {}} for rule in policy.rules],
        document_requirements=[{"id": requirement.id, "document_type": requirement.document_type, "description": requirement.description, "required": requirement.required} for requirement in policy.document_requirements],
    )


def _latest_eligibility(db: Session, application_id: UUID) -> EligibilityResponse | None:
    result = db.scalar(select(EligibilityCheck).where(EligibilityCheck.application_id == application_id).order_by(EligibilityCheck.checked_at.desc()))
    if result is None:
        return None
    return EligibilityResponse(id=result.id, application_id=result.application_id, patient_id=result.patient_id, status=result.status, details=result.details or {}, checked_at=result.checked_at)


def _application_response(db: Session, application: InsuranceApplication) -> InsuranceApplicationResponse:
    package = application.package
    scheme = package.scheme
    provider = scheme.provider
    return InsuranceApplicationResponse(
        id=application.id, patient_id=application.patient_id, admission_id=application.admission_id,
        provider_id=provider.id, provider_name=provider.name, scheme_id=scheme.id, scheme_name=scheme.name,
        package_id=package.id, package_name=package.name, policy_version_id=application.policy_version_id,
        policy_version_number=application.policy_version.version_number, status=application.status,
        requested_amount=application.requested_amount,
        created_at=application.created_at, submitted_at=application.submitted_at,
        latest_eligibility=_latest_eligibility(db, application.id),
        history=[{"id": item.id, "previous_status": item.previous_status, "new_status": item.new_status,
                  "changed_by_user_id": item.changed_by_user_id, "notes": item.notes, "changed_at": item.changed_at}
                 for item in application.history],
        insurer=insurer_summary(db, application),
    )


def _unique_conflict(db: Session, action) -> object:
    try:
        result = action()
        db.commit()
        return result
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Duplicate or invalid insurance configuration") from None


@router.get("/providers", response_model=list[InsuranceProviderResponse])
def list_providers(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> list[InsuranceProviderResponse]:
    return list(db.scalars(select(InsuranceProvider).order_by(InsuranceProvider.name)).all())


@router.post("/providers", response_model=InsuranceProviderResponse, status_code=status.HTTP_201_CREATED)
def create_provider(payload: InsuranceProviderCreateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> InsuranceProviderResponse:
    provider = InsuranceProvider(**payload.model_dump())
    db.add(provider)
    _unique_conflict(db, db.flush)
    record_audit(db, action="insurance_provider_created", entity_type="InsuranceProvider", entity_id=provider.id, actor_user_id=admin.id)
    db.commit(); db.refresh(provider)
    return provider


@router.patch("/providers/{provider_id}", response_model=InsuranceProviderResponse)
def update_provider(provider_id: UUID, payload: InsuranceProviderUpdateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> InsuranceProviderResponse:
    provider = _provider(db, provider_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(provider, field, value)
    try:
        db.flush(); record_audit(db, action="insurance_provider_updated", entity_type="InsuranceProvider", entity_id=provider.id, actor_user_id=admin.id); db.commit()
    except IntegrityError:
        db.rollback(); raise HTTPException(status_code=409, detail="Provider name already exists") from None
    db.refresh(provider)
    return provider


@router.get("/schemes", response_model=list[InsuranceSchemeResponse])
def list_schemes(provider_id: UUID | None = Query(default=None), db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN, UserRole.PATIENT))) -> list[InsuranceSchemeResponse]:
    query = select(InsuranceScheme).order_by(InsuranceScheme.name)
    if provider_id is not None:
        query = query.where(InsuranceScheme.provider_id == provider_id)
    return [_scheme_response(item) for item in db.scalars(query).all()]


@router.post("/schemes", response_model=InsuranceSchemeResponse, status_code=status.HTTP_201_CREATED)
def create_scheme(payload: InsuranceSchemeCreateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> InsuranceSchemeResponse:
    provider = _provider(db, payload.provider_id)
    if not provider.is_active:
        raise HTTPException(status_code=400, detail="Provider is inactive")
    scheme = InsuranceScheme(**payload.model_dump()); db.add(scheme)
    try:
        db.flush(); record_audit(db, action="insurance_scheme_created", entity_type="InsuranceScheme", entity_id=scheme.id, actor_user_id=admin.id); db.commit()
    except IntegrityError:
        db.rollback(); raise HTTPException(status_code=409, detail="Scheme code already exists") from None
    db.refresh(scheme)
    return _scheme_response(scheme)


@router.patch("/schemes/{scheme_id}", response_model=InsuranceSchemeResponse)
def update_scheme(scheme_id: UUID, payload: InsuranceSchemeUpdateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> InsuranceSchemeResponse:
    scheme = _scheme(db, scheme_id)
    for field, value in payload.model_dump(exclude_unset=True).items(): setattr(scheme, field, value)
    record_audit(db, action="insurance_scheme_updated", entity_type="InsuranceScheme", entity_id=scheme.id, actor_user_id=admin.id); db.commit(); db.refresh(scheme)
    return _scheme_response(scheme)


@router.get("/packages", response_model=list[InsurancePackageResponse])
def list_packages(scheme_id: UUID | None = Query(default=None), db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN, UserRole.PATIENT))) -> list[InsurancePackageResponse]:
    query = select(InsurancePackage).order_by(InsurancePackage.name)
    if scheme_id is not None: query = query.where(InsurancePackage.scheme_id == scheme_id)
    return [_package_response(item) for item in db.scalars(query).all()]


@router.post("/packages", response_model=InsurancePackageResponse, status_code=status.HTTP_201_CREATED)
def create_package(payload: InsurancePackageCreateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> InsurancePackageResponse:
    scheme = _scheme(db, payload.scheme_id)
    if not scheme.is_active or not scheme.provider.is_active:
        raise HTTPException(status_code=400, detail="Scheme or provider is inactive")
    package = InsurancePackage(**payload.model_dump()); db.add(package)
    try:
        db.flush(); record_audit(db, action="insurance_package_created", entity_type="InsurancePackage", entity_id=package.id, actor_user_id=admin.id); db.commit()
    except IntegrityError:
        db.rollback(); raise HTTPException(status_code=409, detail="Package code already exists") from None
    db.refresh(package)
    return _package_response(package)


@router.patch("/packages/{package_id}", response_model=InsurancePackageResponse)
def update_package(package_id: UUID, payload: InsurancePackageUpdateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> InsurancePackageResponse:
    package = _package(db, package_id)
    for field, value in payload.model_dump(exclude_unset=True).items(): setattr(package, field, value)
    record_audit(db, action="insurance_package_updated", entity_type="InsurancePackage", entity_id=package.id, actor_user_id=admin.id); db.commit(); db.refresh(package)
    return _package_response(package)


@router.get("/policies", response_model=list[PolicyVersionResponse])
def list_policies(package_id: UUID | None = Query(default=None), db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN, UserRole.PATIENT))) -> list[PolicyVersionResponse]:
    query = select(PolicyVersion).order_by(PolicyVersion.package_id, PolicyVersion.version_number.desc())
    if package_id is not None: query = query.where(PolicyVersion.package_id == package_id)
    return [_policy_response(item) for item in db.scalars(query).all()]


@router.post("/policies", response_model=PolicyVersionResponse, status_code=status.HTTP_201_CREATED)
def create_policy(payload: PolicyVersionCreateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> PolicyVersionResponse:
    package = _package(db, payload.package_id)
    if not package.is_active or not package.scheme.is_active or not package.scheme.provider.is_active:
        raise HTTPException(status_code=400, detail="Package, scheme, or provider is inactive")
    latest = db.scalar(select(func.max(PolicyVersion.version_number)).where(PolicyVersion.package_id == package.id)) or 0
    existing = db.scalars(select(PolicyVersion).where(PolicyVersion.package_id == package.id)).all()
    for version in existing:
        if version.effective_to is None and payload.effective_from > version.effective_from:
            version.effective_to = payload.effective_from.fromordinal(payload.effective_from.toordinal() - 1)
        elif version.effective_to is None or payload.effective_from <= version.effective_to:
            if payload.effective_to is None or version.effective_from <= payload.effective_to:
                raise HTTPException(status_code=400, detail="Policy effective dates overlap an existing version")
    policy = PolicyVersion(package_id=package.id, version_number=latest + 1, effective_from=payload.effective_from, effective_to=payload.effective_to, policy_details=payload.policy_details)
    policy.rules = [PolicyRule(**rule.model_dump()) for rule in payload.rules]
    policy.document_requirements = [DocumentRequirement(**requirement.model_dump()) for requirement in payload.document_requirements]
    db.add(policy)
    try:
        db.flush(); record_audit(db, action="insurance_policy_version_created", entity_type="PolicyVersion", entity_id=policy.id, actor_user_id=admin.id); db.commit()
    except IntegrityError:
        db.rollback(); raise HTTPException(status_code=409, detail="Policy version conflicts with existing data") from None
    db.refresh(policy)
    return _policy_response(policy)


@router.get("/applications", response_model=list[InsuranceApplicationResponse])
def list_applications(db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> list[InsuranceApplicationResponse]:
    return [_application_response(db, item) for item in db.scalars(select(InsuranceApplication).order_by(InsuranceApplication.created_at.desc())).all()]


@router.post("/applications", response_model=InsuranceApplicationResponse, status_code=status.HTTP_201_CREATED)
def create_application(payload: InsuranceApplicationCreateRequest, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.ADMIN, UserRole.PATIENT))) -> InsuranceApplicationResponse:
    if user.role == UserRole.PATIENT:
        if user.patient is None:
            raise HTTPException(status_code=404, detail="Patient profile not found")
        patient_id = user.patient.id
    elif payload.patient_id is not None:
        patient_id = payload.patient_id
    else:
        raise HTTPException(status_code=422, detail="patient_id is required for administrators")
    patient = _patient(db, patient_id)
    admission = db.get(Admission, payload.admission_id)
    if admission is None or admission.patient_id != patient.id or admission.status != AdmissionStatus.ADMITTED:
        raise HTTPException(status_code=400, detail="Application requires an active admission belonging to the patient")
    package = _package(db, payload.package_id)
    policy = db.get(PolicyVersion, payload.policy_version_id)
    if not package.is_active or not package.scheme.is_active or not package.scheme.provider.is_active:
        raise HTTPException(status_code=400, detail="Package, scheme, or provider is inactive")
    today = date.today()
    if policy is None or policy.package_id != package.id or policy.effective_from > today or (policy.effective_to is not None and policy.effective_to < today):
        raise HTTPException(status_code=400, detail="Policy version is not applicable to this application")
    application = InsuranceApplication(patient_id=patient.id, admission_id=admission.id, requested_amount=payload.requested_amount,
                                       package_id=package.id, policy_version_id=policy.id, status=ApplicationStatus.DRAFT)
    db.add(application)
    try:
        db.flush()
        db.add(InsuranceApplicationHistory(application_id=application.id, previous_status=None,
                                            new_status=ApplicationStatus.DRAFT, changed_by_user_id=user.id,
                                            notes="Application created"))
        record_audit(db, action="insurance_application_created", entity_type="InsuranceApplication", entity_id=application.id, actor_user_id=user.id); db.commit()
    except IntegrityError:
        db.rollback(); raise HTTPException(status_code=409, detail="Invalid or duplicate insurance application") from None
    db.refresh(application)
    return _application_response(db, application)


@router.get("/applications/{application_id}/history", response_model=list[dict])
def application_history(application_id: UUID, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.ADMIN, UserRole.PATIENT))) -> list[dict]:
    application = db.get(InsuranceApplication, application_id)
    if application is None: raise HTTPException(status_code=404, detail="Insurance application not found")
    if user.role == UserRole.PATIENT and (user.patient is None or application.patient_id != user.patient.id):
        raise HTTPException(status_code=403, detail="Patients may only view their own applications")
    return [{"id": item.id, "previous_status": item.previous_status, "new_status": item.new_status,
             "changed_by_user_id": item.changed_by_user_id, "notes": item.notes, "changed_at": item.changed_at}
            for item in application.history]


@router.get("/applications/{application_id}", response_model=InsuranceApplicationResponse)
def get_application(application_id: UUID, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.ADMIN, UserRole.PATIENT))) -> InsuranceApplicationResponse:
    application = db.get(InsuranceApplication, application_id)
    if application is None: raise HTTPException(status_code=404, detail="Insurance application not found")
    if user.role == UserRole.PATIENT and (user.patient is None or application.patient_id != user.patient.id):
        raise HTTPException(status_code=403, detail="Patients may only view their own applications")
    return _application_response(db, application)


@router.get("/patient/me", response_model=list[InsuranceApplicationResponse])
def patient_applications(db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.PATIENT))) -> list[InsuranceApplicationResponse]:
    if user.patient is None: raise HTTPException(status_code=404, detail="Patient profile not found")
    applications = db.scalars(select(InsuranceApplication).where(InsuranceApplication.patient_id == user.patient.id).order_by(InsuranceApplication.created_at.desc())).all()
    return [_application_response(db, item) for item in applications]


@router.patch("/applications/{application_id}/status", response_model=InsuranceApplicationResponse)
def update_application_status(application_id: UUID, payload: InsuranceApplicationStatusRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> InsuranceApplicationResponse:
    application = db.get(InsuranceApplication, application_id)
    if application is None: raise HTTPException(status_code=404, detail="Insurance application not found")
    allowed = {ApplicationStatus.DRAFT: {ApplicationStatus.SUBMITTED}, ApplicationStatus.SUBMITTED: {ApplicationStatus.UNDER_REVIEW}}
    if payload.status not in allowed.get(application.status, set()):
        raise HTTPException(status_code=400, detail="Invalid application status transition")
    previous_status = application.status
    application.status = payload.status
    if payload.status == ApplicationStatus.SUBMITTED: application.submitted_at = datetime.now(timezone.utc)
    db.add(InsuranceApplicationHistory(application_id=application.id, previous_status=previous_status,
                                        new_status=payload.status, changed_by_user_id=admin.id,
                                        notes=f"Status changed to {payload.status.value}"))
    record_audit(db, action="insurance_application_status_updated", entity_type="InsuranceApplication", entity_id=application.id, actor_user_id=admin.id); db.commit(); db.refresh(application)
    return _application_response(db, application)


@router.post("/applications/{application_id}/eligibility", response_model=EligibilityResponse)
def check_eligibility(application_id: UUID, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> EligibilityResponse:
    application = db.get(InsuranceApplication, application_id)
    if application is None: raise HTTPException(status_code=404, detail="Insurance application not found")
    result = evaluate_application_eligibility(db, application, actor_user_id=admin.id)
    db.commit(); db.refresh(result)
    return EligibilityResponse(id=result.id, application_id=result.application_id, patient_id=result.patient_id, status=result.status, details=result.details, checked_at=result.checked_at)
