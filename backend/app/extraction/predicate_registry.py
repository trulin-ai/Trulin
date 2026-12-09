"""
Canonical Predicate Registry (Sprint 2 / Layer 5-7).
Defines versioned, controlled enterprise policy predicates to prevent
unconstrained generic verbs ('specifies', 'be', 'defines', 'override')
from being approved as canonical policy assertions.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Optional, Set, Tuple


class CanonicalPredicate(str, Enum):
    """Controlled canonical predicate vocabulary for enterprise governance."""

    # Policy Entitlements & Windows
    HAS_RETURN_WINDOW = "has_return_window"
    HAS_RETURN_DEADLINE = "has_return_deadline"
    HAS_REFUND_PERCENTAGE = "has_refund_percentage"
    HAS_REFUND_ELIGIBILITY = "has_refund_eligibility"
    HAS_REFUND_METHOD = "has_refund_method"
    HAS_POSTING_DURATION = "has_posting_duration"
    HAS_STAGE_DURATION = "has_stage_duration"
    HAS_CANCELLATION_WINDOW = "has_cancellation_window"
    HAS_PRICE_ADJUSTMENT_WINDOW = "has_price_adjustment_window"
    HAS_REPORTING_WINDOW = "has_reporting_window"
    HAS_TRIAL_REFUND_WINDOW = "has_trial_refund_window"
    HAS_CONTENT_VIEW_REFUND_WINDOW = "has_content_view_refund_window"
    HAS_REFUND_PROCESSING_DURATION = "has_refund_processing_duration"

    # Cancellation States & Post-Shipment Outcomes
    HAS_CANCELLATION_ELIGIBILITY = "has_cancellation_eligibility"
    HAS_CANCELLATION_RULE = "has_cancellation_rule"
    HAS_CANCELLATION_REFUND_OUTCOME = "has_cancellation_refund_outcome"
    HAS_CANCELLATION_REFUND_TIMING = "has_cancellation_refund_timing"
    HAS_POST_SHIPMENT_RESOLUTION_PATH = "has_post_shipment_resolution_path"
    HAS_POST_DELIVERY_RESOLUTION_PATH = "has_post_delivery_resolution_path"

    # Warranty Obligations
    HAS_WARRANTY_PERIOD = "has_warranty_period"
    HAS_WARRANTY_REMEDY = "has_warranty_remedy"

    # Authorizations & Risk Gates
    REQUIRES_APPROVAL_ROLE = "requires_approval_role"
    REQUIRES_FRAUD_REVIEW = "requires_fraud_review"

    # Contact Channels & Operational Service Levels
    HAS_CONTACT_CHANNEL = "has_contact_channel"
    HAS_CONTACT_HOURS = "has_contact_hours"
    HAS_CONTACT_PHONE = "has_contact_phone"
    HAS_CONTACT_EMAIL = "has_contact_email"
    HAS_CONTACT_ADDRESS = "has_contact_address"
    HAS_SERVICE_LEVEL_TARGET = "has_service_level_target"

    # Definitions, References & Structured Options
    HAS_INTERNAL_POLICY_REFERENCE = "has_internal_policy_reference"
    HAS_DEFINITION = "has_definition"
    HAS_VALIDITY_RULE = "has_validity_rule"
    HAS_RESOLUTION_OPTION_DETAILS = "has_resolution_option_details"
    HAS_RESOLUTION_PATH = "has_resolution_path"
    HAS_BILLING_SCHEDULE = "has_billing_schedule"
    HAS_RETURN_SHIPPING_RULE = "has_return_shipping_rule"
    HAS_RETURN_LABEL_COST = "has_return_label_cost"
    HAS_DUTIES_AND_TAXES_RULE = "has_duties_and_taxes_rule"
    HAS_REFUND_ALLOCATION_RULE = "has_refund_allocation_rule"
    HAS_DISPUTE_RESOLUTION_RULE = "has_dispute_resolution_rule"
    HAS_IDENTITY_VERIFICATION_REQUIREMENT = "has_identity_verification_requirement"
    HAS_PROVIDER_GOVERNED_TIMELINE = "has_provider_governed_timeline"
    REFERENCES_UNDERLYING_PAYMENT_TIMELINE = "references_underlying_payment_timeline"
    HAS_EXAMPLE_VALUE = "has_example_value"

    # Normalized Domain Behaviors & Atomic Criteria
    RESPONSIBLE_FOR_SHIPPING_COSTS = "responsible_for_shipping_costs"
    COVERS_SHIPPING_COSTS = "covers_shipping_costs"
    MAY_OVERRIDE_STANDARD_TERMS = "may_override_standard_terms"
    CAN_INITIATE_RETURN = "can_initiate_return"
    CAN_CANCEL_BEFORE_SHIPMENT = "can_cancel_before_shipment"
    CAN_CANCEL_BEFORE_TRIAL_ENDS = "can_cancel_before_trial_ends"
    CANNOT_BE_CANCELLED = "cannot_be_cancelled"
    CANNOT_BE_APPLIED_RETROACTIVELY = "cannot_be_applied_retroactively"
    CANNOT_BE_RETURNED_OR_REFUNDED = "cannot_be_returned_or_refunded"
    MUST_PROVIDE_INFORMATION = "must_provide_information"
    HAS_POSTING_SLA_ESTIMATE = "has_posting_sla_estimate"
    PROVIDES_DOCUMENTATION_UPON_REQUEST = "provides_documentation_upon_request"
    MUST_BE_HANDLED_AS_RETURN = "must_be_handled_as_return"
    MAY_RECEIVE_GOODWILL_DISCOUNT = "may_receive_goodwill_discount"
    MAY_APPLY_ADMINISTRATION_FEE = "may_apply_administration_fee"
    MAY_RECEIVE_STORE_CREDIT = "may_receive_store_credit"
    MUST_VERIFY_REFUND_CONDITIONS = "must_verify_refund_conditions"
    REQUIRES_RETURN_WITHIN_APPLICABLE_WINDOW = "requires_return_within_applicable_window"
    MUST_BE_IN_ORIGINAL_CONDITION = "must_be_in_original_condition"
    REQUIRES_VERIFIABLE_ORDER_OR_PURCHASE_PROOF = "requires_verifiable_order_or_purchase_proof"
    HAS_REPLACEMENT_ELIGIBILITY = "has_replacement_eligibility"
    HAS_DISPUTE_RESOLUTION_PREFERENCE = "has_dispute_resolution_preference"
    HAS_EVIDENCE_SUBMISSION_DEADLINE = "has_evidence_submission_deadline"
    HAS_DISPUTE_DECISION_TIMELINE = "has_dispute_decision_timeline"
    HAS_RMA_GENERATION_BEHAVIOR = "has_rma_generation_behavior"
    HAS_DEFAULT_REFUND_DESTINATION = "has_default_refund_destination"
    HAS_EXPIRATION_RULE = "has_expiration_rule"
    HAS_RETURN_CHANNEL_ELIGIBILITY = "has_return_channel_eligibility"
    HAS_PURCHASE_VERIFICATION_REQUIREMENT = "has_purchase_verification_requirement"
    HAS_EXPIRATION_AND_FEE_RULE = "has_expiration_and_fee_rule"
    HAS_REFUND_WINDOW = "has_refund_window"
    HAS_CURRENCY_CONVERSION_RULE = "has_currency_conversion_rule"
    HAS_USAGE_LIMIT = "has_usage_limit"
    HAS_IMPLEMENTATION_RATIONALE = "has_implementation_rationale"
    HAS_REPORTING_REQUIREMENT = "has_reporting_requirement"
    HAS_COURTESY_REPLACEMENT_RULE = "has_courtesy_replacement_rule"
    MAY_ISSUE_REFUND_WITHOUT_RETURN = "may_issue_refund_without_return"
    HAS_FUNDS_DEBIT_OUTCOME = "has_funds_debit_outcome"

    # Enterprise Workforce & Policy Governance
    HAS_CONFIRMED_NOTICE_DURATION = "has_confirmed_notice_duration"
    HAS_PROBATIONARY_NOTICE_DURATION = "has_probationary_notice_duration"
    MUST_RETURN_COMPANY_PROPERTY = "must_return_company_property"
    MAY_RECOVER_SHORT_NOTICE_AMOUNT = "may_recover_short_notice_amount"
    ISSUES_PAY_IN_LIEU_OF_NOTICE = "issues_pay_in_lieu_of_notice"
    PROHIBITS_PAY_IN_LIEU_OF_NOTICE = "prohibits_pay_in_lieu_of_notice"
    APPLIES_TO_EMPLOYMENT_TYPES = "applies_to_employment_types"
    REQUIRES_OFFBOARDING_HANDOVER_TASKS = "requires_offboarding_handover_tasks"
    REFERENCES_GOVERNING_POLICIES = "references_governing_policies"
    HAS_DOCUMENT_METADATA = "has_document_metadata"
    HAS_INTELLECTUAL_PROPERTY_OWNERSHIP = "has_intellectual_property_ownership"
    HAS_LATE_PAYMENT_PENALTY_RATE = "has_late_payment_penalty_rate"
    HAS_WARRANTY_REMEDY_WINDOW = "has_warranty_remedy_window"

    # Commercial & Policy Operations (Slice 3 Refinements)
    OFFERS_STORE_CREDIT_BONUS = "offers_store_credit_bonus"
    HAS_RETURN_FREIGHT_DEDUCTION = "has_return_freight_deduction"
    REQUIRES_RECEIPT_RETENTION = "requires_receipt_retention"
    USES_ORIGINAL_CHARGE_CURRENCY = "uses_original_charge_currency"
    IS_RESPONSIBLE_FOR_DUTY_DRAWBACK = "is_responsible_for_duty_drawback"
    IS_REQUIRED_FOR_REFUND_REQUEST = "is_required_for_refund_request"
    HAS_REFUND_RULE = "has_refund_rule"
    HAS_REVISION_HISTORY = "has_revision_history"
    CANNOT_BE_REFUNDED_FOR_CASH = "cannot_be_refunded_for_cash"
    HAS_FEE_RULE = "has_fee_rule"
    HAS_PARTIAL_REFUND_RULE = "has_partial_refund_rule"
    HAS_SCHEDULING_REQUIREMENT = "has_scheduling_requirement"
    HAS_DROP_OFF_OPTIONS = "has_drop_off_options"
    MAY_CANCEL_ORDER = "may_cancel_order"
    HAS_PURCHASER_NOTIFICATION_POLICY = "has_purchaser_notification_policy"
    HAS_THIRD_PARTY_POLICY_RULE = "has_third_party_policy_rule"
    HAS_REFUSAL_REFUND_RULE = "has_refusal_refund_rule"
    MAY_APPEAL_RESTRICTIONS = "may_appeal_restrictions"
    HAS_RETENTION_POLICY = "has_retention_policy"
    WILL_ISSUE_REFUND = "will_issue_refund"
    RECEIVES_STORE_CREDIT_BONUS = "receives_store_credit_bonus"
    CAN_PAUSE_SUBSCRIPTION = "can_pause_subscription"
    MAY_REQUEST_FIRST_CHARGE_REFUND = "may_request_first_charge_refund"
    LIMITED_TO = "limited_to"
    HAS_ATTEMPTED_NOT_GUARANTEED = "has_attempted_not_guaranteed"
    HAS_FULL_REFUND_IF_STOPPED_ELSE_RETURN = "has_full_refund_if_stopped_else_return"
    HAS_TRIGGER = "has_trigger"
    HAS_ACTION = "has_action"
    HAS_TYPICAL_RESOLUTION = "has_typical_resolution"

    # Enterprise Policy Matrix & Governance Predicates
    REQUIRES_ACTION = "requires_action"
    HAS_PROCESS_OWNER = "has_process_owner"
    HAS_TARGET_DURATION = "has_target_duration"
    HAS_MAXIMUM_DURATION = "has_maximum_duration"
    HAS_ESCALATION_TRIGGER = "has_escalation_trigger"
    HAS_RECOVERY_ACTION = "has_recovery_action"
    IS_RESPONSIBLE_FOR = "is_responsible_for"
    IS_ACCOUNTABLE_FOR = "is_accountable_for"
    IS_CONSULTED_FOR = "is_consulted_for"
    IS_INFORMED_OF = "is_informed_of"
    IS_REQUIRED_FOR_CLAIM_TYPES = "is_required_for_claim_types"
    HAS_MILEAGE_RATE = "has_mileage_rate"
    HAS_LIMIT_PERIOD = "has_limit_period"
    CAN_APPROVE_OR_DENY = "can_approve_or_deny"
    IS_RESTRICTED_TO = "is_restricted_to"

    # Commercial Agreement & Service Policy Predicates
    HAS_EFFECTIVE_DATE = "has_effective_date"
    HAS_NOTICE_PERIOD = "has_notice_period"
    REQUIRES_PRIOR_WRITTEN_NOTICE = "requires_prior_written_notice"
    HAS_PERMITTED_USE_SCOPE = "has_permitted_use_scope"
    REQUIRES_REASONABLE_EFFORTS = "requires_reasonable_efforts"
    PROVIDES_CUSTOMER_OPTION = "provides_customer_option"
    REQUIRES_COMPLIANCE_VERIFICATION = "requires_compliance_verification"
    HAS_WARRANTY_OBLIGATION = "has_warranty_obligation"
    DISCLAIMS_IMPLIED_WARRANTIES = "disclaims_implied_warranties"
    REMAINS_LIABLE_FOR = "remains_liable_for"
    REQUIRES_RECORD_RETENTION = "requires_record_retention"
    HAS_AUDIT_VERIFICATION_RIGHT = "has_audit_verification_right"
    MAY_SUSPEND_FOR_BREACH = "may_suspend_for_breach"
    PROMPTLY_NOTIFIES_OF_BREACH = "promptly_notifies_of_breach"
    MAY_ASSIGN_AGREEMENT = "may_assign_agreement"
    RESTRICTS_ASSIGNMENT = "restricts_assignment"
    REQUIRES_TAX_PAYMENT = "requires_tax_payment"
    HAS_CONFIDENTIALITY_SURVIVAL = "has_confidentiality_survival"
    HAS_SEVERABILITY_TERMS = "has_severability_terms"
    REQUIRES_MUTUAL_INDEMNIFICATION = "requires_mutual_indemnification"
    MAY_CHOOSE_ALTERNATIVE_OFFERING = "may_choose_alternative_offering"
    HAS_GOVERNING_LAW = "has_governing_law"

    # GenAI & Policy Prohibition Predicates
    PROHIBITS_GENERATION = "prohibits_generation"
    PROHIBITS_ENGAGEMENT = "prohibits_engagement"
    PROHIBITS_FACILITATION = "prohibits_facilitation"
    PROHIBITS_MISREPRESENTATION = "prohibits_misrepresentation"
    PROHIBITS_CREATION = "prohibits_creation"
    MAY_CREATE = "may_create"
    REQUIRES_HUMAN_OVERSIGHT_FOR_HIGH_RISK_AUTOMATED_DECISIONS = "requires_human_oversight_for_high_risk_automated_decisions"
    EXCLUDES_INDEMNIFICATION_OBLIGATION = "excludes_indemnification_obligation"
    MAY_TERMINATE_FOR_CONVENIENCE = "may_terminate_for_convenience"
    REQUIRES_SECURE_STORAGE_UNTIL_PHYSICAL_DESTRUCTION = "requires_secure_storage_until_physical_destruction"
    REQUIRES_SECURE_RECYCLING_OF_RETIRED_STORAGE = "requires_secure_recycling_of_retired_storage"
    MAY_ISSUE_DELETION_REQUESTS_AUTOMATICALLY = "may_issue_deletion_requests_automatically"
    REQUIRES_FEE_DISCLOSURE_CONSENT = "requires_fee_disclosure_consent"
    MAY_TERMINATE_FOR_LEGAL_VIOLATION = "may_terminate_for_legal_violation"
    MAY_TERMINATE_FOR_INACTIVITY_AFTER_NOTICE = "may_terminate_for_inactivity_after_notice"

    # Batch 1: Google Security Predicates
    REQUIRES_TEMPORARY_ACCESS_ON_DEMAND_GRANT = "requires_temporary_access_on_demand_grant"
    REQUIRES_CUSTOMER_APPROVAL_FOR_SUPPORT_ACCESS = "requires_customer_approval_for_support_access"
    REQUIRES_SECURITY_AND_PRIVACY_TRAINING = "requires_security_and_privacy_training"
    REQUIRES_CUSTOMER_NOTIFICATION_OF_DATA_REQUESTS = "requires_customer_notification_of_data_requests"
    REQUIRES_LAWFUL_PROCESS_FOR_DATA_DISCLOSURE = "requires_lawful_process_for_data_disclosure"
    REQUIRES_DATA_OWNER_RESPONSIBILITY = "requires_data_owner_responsibility"
    REQUIRES_MFA_AND_BIOMETRIC_DATA_CENTER_ACCESS = "requires_mfa_and_biometric_data_center_access"

    # Batch 2: Google Voice Emergency-Service Predicates
    REQUIRES_ACCURATE_EMERGENCY_ADDRESS_REGISTRATION = "requires_accurate_emergency_address_registration"
    REQUIRES_EMERGENCY_ADDRESS_UPDATE_NOTIFICATION = "requires_emergency_address_update_notification"
    MAY_NOT_SUPPORT_EMERGENCY_ALERTS = "may_not_support_emergency_alerts"
    MAY_NOT_SUPPORT_TEXT_TO_EMERGENCY_SERVICES = "may_not_support_text_to_emergency_services"

    # Batch 3: GCP Deprecation Notice Predicate
    REQUIRES_12_MONTH_DEPRECATION_NOTICE = "requires_12_month_deprecation_notice"

    # Cycle 4: Workspace, Privacy, and GCP Notice/Billing Predicates
    WILL_NOT_USE_CUSTOMER_DATA_FOR_AI_TRAINING = "will_not_use_customer_data_for_ai_training"
    IS_SOLELY_RESPONSIBLE_FOR = "is_solely_responsible_for"
    REQUIRES_PROMPT_REMOVAL_OR_REASSIGNMENT_OF_UNUSED_ACCOUNTS = "requires_prompt_removal_or_reassignment_of_unused_accounts"
    REQUIRES_USER_CONSENT_FOR_NEW_PURPOSES = "requires_user_consent_for_new_purposes"
    REQUIRES_30_DAY_CHANGE_NOTICE = "requires_30_day_change_notice"
    ISSUES_BILLING_REFUNDS_AS_SERVICE_CREDITS = "issues_billing_refunds_as_service_credits"
    REQUIRES_PAYMENT_BY_DUE_DATE = "requires_payment_by_due_date"

    # Cycle 5: Workspace GenAI, Google Meet Emergency, and GCP Lifecycle/Notice Predicates
    WILL_NOT_USE_CUSTOMER_DATA_FOR_AI_TRAINING_WITHOUT_PERMISSION = "will_not_use_customer_data_for_ai_training_without_permission"
    PROHIBITS_CLINICAL_OR_MEDICAL_AI_USE = "prohibits_clinical_or_medical_ai_use"
    PROHIBITS_EXCEEDING_AI_SERVICE_LIMITS = "prohibits_exceeding_ai_service_limits"
    PROHIBITS_REVERSE_ENGINEERING_GENERATED_OUTPUT = "prohibits_reverse_engineering_generated_output"
    MAY_SUSPEND_OR_TERMINATE_FOR_POLICY_VIOLATION = "may_suspend_or_terminate_for_policy_violation"
    MAY_NOT_SUPPORT_EMERGENCY_CALLS_VIA_ONE_WAY_DIALING = "may_not_support_emergency_calls_via_one_way_dialing"
    REQUIRES_ALTERNATIVE_EMERGENCY_CALLING_ACCESS = "requires_alternative_emergency_calling_access"
    REQUIRES_15_DAY_NON_RENEWAL_NOTICE = "requires_15_day_non_renewal_notice"
    TERMINATES_ACCESS_ON_NON_RENEWAL = "terminates_access_on_non_renewal"
    REQUIRES_LEGAL_NOTICE_TO_DESIGNATED_ADDRESS = "requires_legal_notice_to_designated_address"


class PredicateRegistry:
    """
    Registry for validating, normalizing, and shielding enterprise policy predicates.
    """

    CANONICAL_PREDICATES: Set[str] = {p.value for p in CanonicalPredicate}

    GOVERNED_V2_PREDICATES: Set[str] = {
        "requires",
        "prohibits",
        "permits",
        "specifies",
        "applies_to",
        "defines",
    }

    VERB_NORMALIZATION_MAP_V2: dict[str, str] = {
        "provide": "specifies",
        "provides": "specifies",
        "require": "requires",
        "requires": "requires",
        "include": "specifies",
        "includes": "specifies",
        "share": "specifies",
        "shares": "specifies",
        "ensure": "requires",
        "ensures": "requires",
        "send": "specifies",
        "sends": "specifies",
        "receive": "specifies",
        "receives": "specifies",
        "turn": "specifies",
        "turns": "specifies",
        "choose": "permits",
        "chooses": "permits",
    }

    @classmethod
    def normalize_verb_v2(cls, predicate: str) -> tuple[str, bool]:
        """Normalize supported common action verbs to governed V2 predicates without changing modality."""
        if not predicate:
            return predicate, False
        p_clean = predicate.strip().lower()
        if p_clean in cls.VERB_NORMALIZATION_MAP_V2:
            return cls.VERB_NORMALIZATION_MAP_V2[p_clean], True
        return predicate, False

    DISALLOWED_GENERIC_VERBS: Set[str] = {
        "be", "is", "are", "defines", "specifies", "cover", "covers", "return", "returns",
        "issue", "start", "verify", "override", "has_refund", "have", "has",
        "must_satisfy_requirement", "apply", "offer", "specifies_governing_rule",
    }

    RAW_PHRASE_MAPPINGS = {
        "must verify each condition": CanonicalPredicate.MUST_VERIFY_REFUND_CONDITIONS.value,
        "must verify refund conditions": CanonicalPredicate.MUST_VERIFY_REFUND_CONDITIONS.value,
        "can start a return": CanonicalPredicate.CAN_INITIATE_RETURN.value,
        "can start their return": CanonicalPredicate.CAN_INITIATE_RETURN.value,
        "start return": CanonicalPredicate.CAN_INITIATE_RETURN.value,
        "may override these terms": CanonicalPredicate.MAY_OVERRIDE_STANDARD_TERMS.value,
        "may override standard terms": CanonicalPredicate.MAY_OVERRIDE_STANDARD_TERMS.value,
        "override standard terms": CanonicalPredicate.MAY_OVERRIDE_STANDARD_TERMS.value,
        "requires manager approval": CanonicalPredicate.REQUIRES_APPROVAL_ROLE.value,
        "team lead approval required": CanonicalPredicate.REQUIRES_APPROVAL_ROLE.value,
        "manager approval required": CanonicalPredicate.REQUIRES_APPROVAL_ROLE.value,
        "director approval required": CanonicalPredicate.REQUIRES_APPROVAL_ROLE.value,
        "fraud review required": CanonicalPredicate.REQUIRES_FRAUD_REVIEW.value,
        "secondary fraud review": CanonicalPredicate.REQUIRES_FRAUD_REVIEW.value,
        "must provide information": CanonicalPredicate.MUST_PROVIDE_INFORMATION.value,
        "has posting sla estimate": CanonicalPredicate.HAS_POSTING_SLA_ESTIMATE.value,
        "cannot be cancelled": CanonicalPredicate.CANNOT_BE_CANCELLED.value,
        "cannot be applied retroactively": CanonicalPredicate.CANNOT_BE_APPLIED_RETROACTIVELY.value,
        "cannot be returned or refunded": CanonicalPredicate.CANNOT_BE_RETURNED_OR_REFUNDED.value,
        "can be cancelled": CanonicalPredicate.HAS_CANCELLATION_ELIGIBILITY.value,
        "can it be cancelled": CanonicalPredicate.HAS_CANCELLATION_ELIGIBILITY.value,
        "cancel before shipment": CanonicalPredicate.CAN_CANCEL_BEFORE_SHIPMENT.value,
        "can cancel before shipment": CanonicalPredicate.CAN_CANCEL_BEFORE_SHIPMENT.value,
        "cancel before trial ends": CanonicalPredicate.CAN_CANCEL_BEFORE_TRIAL_ENDS.value,
        "can cancel before trial ends": CanonicalPredicate.CAN_CANCEL_BEFORE_TRIAL_ENDS.value,
        "cancel before the trial ends": CanonicalPredicate.CAN_CANCEL_BEFORE_TRIAL_ENDS.value,
        "provides documentation upon request": CanonicalPredicate.PROVIDES_DOCUMENTATION_UPON_REQUEST.value,
        "provide documentation upon request": CanonicalPredicate.PROVIDES_DOCUMENTATION_UPON_REQUEST.value,
        "provides commercial invoice upon request": CanonicalPredicate.PROVIDES_DOCUMENTATION_UPON_REQUEST.value,
        "will provide commercial invoice": CanonicalPredicate.PROVIDES_DOCUMENTATION_UPON_REQUEST.value,
        "must be handled as return": CanonicalPredicate.MUST_BE_HANDLED_AS_RETURN.value,
        "shipped order must be handled as return": CanonicalPredicate.HAS_POST_SHIPMENT_RESOLUTION_PATH.value,
        "goodwill discount": CanonicalPredicate.MAY_RECEIVE_GOODWILL_DISCOUNT.value,
        "administration fee": CanonicalPredicate.MAY_APPLY_ADMINISTRATION_FEE.value,
        "apply administration fee": CanonicalPredicate.MAY_APPLY_ADMINISTRATION_FEE.value,
        "store credit": CanonicalPredicate.MAY_RECEIVE_STORE_CREDIT.value,
        "offer store credit": CanonicalPredicate.MAY_RECEIVE_STORE_CREDIT.value,
        "receive store credit": CanonicalPredicate.MAY_RECEIVE_STORE_CREDIT.value,
        "full refund within 3–5 days": CanonicalPredicate.HAS_CANCELLATION_REFUND_TIMING.value,
        "full refund within 3-5 days": CanonicalPredicate.HAS_CANCELLATION_REFUND_TIMING.value,
        "see section 9": CanonicalPredicate.HAS_INTERNAL_POLICY_REFERENCE.value,
        "see section 14": CanonicalPredicate.HAS_INTERNAL_POLICY_REFERENCE.value,
        "covered by warranty": CanonicalPredicate.HAS_RESOLUTION_PATH.value,
        "governing rule": CanonicalPredicate.HAS_VALIDITY_RULE.value,
        "specifies governing rule": CanonicalPredicate.HAS_VALIDITY_RULE.value,
        "lost or stolen gift cards": CanonicalPredicate.HAS_REPLACEMENT_ELIGIBILITY.value,
        "lost or stolen gift card": CanonicalPredicate.HAS_REPLACEMENT_ELIGIBILITY.value,
        "gift card replacement": CanonicalPredicate.HAS_REPLACEMENT_ELIGIBILITY.value,
        "resolve directly": CanonicalPredicate.HAS_DISPUTE_RESOLUTION_PREFERENCE.value,
        "contact us before filing a dispute": CanonicalPredicate.HAS_DISPUTE_RESOLUTION_PREFERENCE.value,
        "dispute resolution preference": CanonicalPredicate.HAS_DISPUTE_RESOLUTION_PREFERENCE.value,
        "submit evidence within 7 days": CanonicalPredicate.HAS_EVIDENCE_SUBMISSION_DEADLINE.value,
        "evidence submission within 7 days": CanonicalPredicate.HAS_EVIDENCE_SUBMISSION_DEADLINE.value,
        "evidence submission deadline": CanonicalPredicate.HAS_EVIDENCE_SUBMISSION_DEADLINE.value,
        "issuer decides within 30–90 days": CanonicalPredicate.HAS_DISPUTE_DECISION_TIMELINE.value,
        "issuer decides within 30-90 days": CanonicalPredicate.HAS_DISPUTE_DECISION_TIMELINE.value,
        "dispute decision timeline": CanonicalPredicate.HAS_DISPUTE_DECISION_TIMELINE.value,
        "portal returns generate rma": CanonicalPredicate.HAS_RMA_GENERATION_BEHAVIOR.value,
        "online requests generate rma": CanonicalPredicate.HAS_RMA_GENERATION_BEHAVIOR.value,
        "rma generation behavior": CanonicalPredicate.HAS_RMA_GENERATION_BEHAVIOR.value,
        "original payment method": CanonicalPredicate.HAS_DEFAULT_REFUND_DESTINATION.value,
        "can approve or deny": CanonicalPredicate.CAN_APPROVE_OR_DENY.value,
        "approve or deny": CanonicalPredicate.CAN_APPROVE_OR_DENY.value,
        "only possible with": CanonicalPredicate.IS_RESTRICTED_TO.value,
        "refunded to original payment method": CanonicalPredicate.HAS_DEFAULT_REFUND_DESTINATION.value,
        "default refund destination": CanonicalPredicate.HAS_DEFAULT_REFUND_DESTINATION.value,
        "never expire": CanonicalPredicate.HAS_EXPIRATION_RULE.value,
        "no expiration": CanonicalPredicate.HAS_EXPIRATION_RULE.value,
        "carry no fees": CanonicalPredicate.HAS_EXPIRATION_RULE.value,
        "gift cards never expire": CanonicalPredicate.HAS_EXPIRATION_AND_FEE_RULE.value,
        "has expiration rule": CanonicalPredicate.HAS_EXPIRATION_RULE.value,
        "gift cards never expire and carry no fees": CanonicalPredicate.HAS_EXPIRATION_AND_FEE_RULE.value,
        "never expire and carry no fees": CanonicalPredicate.HAS_EXPIRATION_AND_FEE_RULE.value,
        "has expiration and fee rule": CanonicalPredicate.HAS_EXPIRATION_AND_FEE_RULE.value,
        "references underlying payment timeline": CanonicalPredicate.REFERENCES_UNDERLYING_PAYMENT_TIMELINE.value,
        "same as card": CanonicalPredicate.REFERENCES_UNDERLYING_PAYMENT_TIMELINE.value,
        "items bought in-store": CanonicalPredicate.HAS_RETURN_CHANNEL_ELIGIBILITY.value,
        "bought in-store": CanonicalPredicate.HAS_RETURN_CHANNEL_ELIGIBILITY.value,
        "return channel eligibility": CanonicalPredicate.HAS_RETURN_CHANNEL_ELIGIBILITY.value,
        "has return channel eligibility": CanonicalPredicate.HAS_RETURN_CHANNEL_ELIGIBILITY.value,
        "order number or proof of purchase": CanonicalPredicate.HAS_PURCHASE_VERIFICATION_REQUIREMENT.value,
        "proof of purchase can be verified": CanonicalPredicate.HAS_PURCHASE_VERIFICATION_REQUIREMENT.value,
        "purchase verification requirement": CanonicalPredicate.HAS_PURCHASE_VERIFICATION_REQUIREMENT.value,
        "has purchase verification requirement": CanonicalPredicate.HAS_PURCHASE_VERIFICATION_REQUIREMENT.value,
        "encourage customers to contact us": CanonicalPredicate.HAS_DISPUTE_RESOLUTION_PREFERENCE.value,
        "video course refund": CanonicalPredicate.HAS_CONTENT_VIEW_REFUND_WINDOW.value,
        "video courses may be refunded": CanonicalPredicate.HAS_CONTENT_VIEW_REFUND_WINDOW.value,
        "content view refund window": CanonicalPredicate.HAS_CONTENT_VIEW_REFUND_WINDOW.value,
        "refund speed": CanonicalPredicate.HAS_REFUND_PROCESSING_DURATION.value,
        "refund processing duration": CanonicalPredicate.HAS_REFUND_PROCESSING_DURATION.value,
        "currency conversion": CanonicalPredicate.HAS_CURRENCY_CONVERSION_RULE.value,
        "has currency conversion rule": CanonicalPredicate.HAS_CURRENCY_CONVERSION_RULE.value,
        "exchange differences are not compensated": CanonicalPredicate.HAS_CURRENCY_CONVERSION_RULE.value,
        "keep it limit": CanonicalPredicate.HAS_USAGE_LIMIT.value,
        "has usage limit": CanonicalPredicate.HAS_USAGE_LIMIT.value,
        "fraud-prevention rationale": CanonicalPredicate.HAS_IMPLEMENTATION_RATIONALE.value,
        "has implementation rationale": CanonicalPredicate.HAS_IMPLEMENTATION_RATIONALE.value,
        "stolen package reporting": CanonicalPredicate.HAS_REPORTING_REQUIREMENT.value,
        "has reporting requirement": CanonicalPredicate.HAS_REPORTING_REQUIREMENT.value,
        "courtesy replacement": CanonicalPredicate.HAS_COURTESY_REPLACEMENT_RULE.value,
        "has courtesy replacement rule": CanonicalPredicate.HAS_COURTESY_REPLACEMENT_RULE.value,
        "chargeback resolution preference": CanonicalPredicate.HAS_DISPUTE_RESOLUTION_PREFERENCE.value,
        "has dispute resolution preference": CanonicalPredicate.HAS_DISPUTE_RESOLUTION_PREFERENCE.value,
        "items returned after 90 days": CanonicalPredicate.HAS_REFUND_ELIGIBILITY.value,
        "returned after 90 days": CanonicalPredicate.HAS_REFUND_ELIGIBILITY.value,
        "after 90 days": CanonicalPredicate.HAS_REFUND_ELIGIBILITY.value,
        "perishable goods past 14 days": CanonicalPredicate.HAS_REFUND_ELIGIBILITY.value,
        "corrupt or inaccessible digital files": CanonicalPredicate.HAS_REFUND_WINDOW.value,
        "corrupt or inaccessible digital product": CanonicalPredicate.HAS_REFUND_WINDOW.value,
        "damaged items under $40": CanonicalPredicate.MAY_ISSUE_REFUND_WITHOUT_RETURN.value,
        "damaged item valued under $40": CanonicalPredicate.MAY_ISSUE_REFUND_WITHOUT_RETURN.value,
        "funds are debited": CanonicalPredicate.HAS_FUNDS_DEBIT_OUTCOME.value,
        "has funds debit outcome": CanonicalPredicate.HAS_FUNDS_DEBIT_OUTCOME.value,

        # Commercial Agreement & Governance Phrase Normalizations
        "take effect on": CanonicalPredicate.HAS_EFFECTIVE_DATE.value,
        "takes effect on": CanonicalPredicate.HAS_EFFECTIVE_DATE.value,
        "shall take effect on": CanonicalPredicate.HAS_EFFECTIVE_DATE.value,
        "takes effect": CanonicalPredicate.HAS_EFFECTIVE_DATE.value,
        "take place upon": CanonicalPredicate.HAS_NOTICE_PERIOD.value,
        "takes place upon": CanonicalPredicate.HAS_NOTICE_PERIOD.value,
        "not fewer than 30-days' notice": CanonicalPredicate.REQUIRES_PRIOR_WRITTEN_NOTICE.value,
        "not fewer than 30 days notice": CanonicalPredicate.REQUIRES_PRIOR_WRITTEN_NOTICE.value,
        "use commercially reasonable efforts": CanonicalPredicate.REQUIRES_REASONABLE_EFFORTS.value,
        "commercially reasonable efforts": CanonicalPredicate.REQUIRES_REASONABLE_EFFORTS.value,
        "use the information obtained in compliance": CanonicalPredicate.HAS_PERMITTED_USE_SCOPE.value,
        "compliance verification": CanonicalPredicate.REQUIRES_COMPLIANCE_VERIFICATION.value,
        "provide customer a choice": CanonicalPredicate.PROVIDES_CUSTOMER_OPTION.value,
        "provide customer choice": CanonicalPredicate.PROVIDES_CUSTOMER_OPTION.value,
        "customer choice": CanonicalPredicate.MAY_CHOOSE_ALTERNATIVE_OFFERING.value,
        "warrants that": CanonicalPredicate.HAS_WARRANTY_OBLIGATION.value,
        "warrant that": CanonicalPredicate.HAS_WARRANTY_OBLIGATION.value,
        "represents and warrants": CanonicalPredicate.HAS_WARRANTY_OBLIGATION.value,
        "represent and warrant": CanonicalPredicate.HAS_WARRANTY_OBLIGATION.value,
        "disclaims all implied warranties": CanonicalPredicate.DISCLAIMS_IMPLIED_WARRANTIES.value,
        "disclaim all implied warranties": CanonicalPredicate.DISCLAIMS_IMPLIED_WARRANTIES.value,
        "without warranty of any kind": CanonicalPredicate.DISCLAIMS_IMPLIED_WARRANTIES.value,
        "as is without warranty": CanonicalPredicate.DISCLAIMS_IMPLIED_WARRANTIES.value,
        "remains liable for": CanonicalPredicate.REMAINS_LIABLE_FOR.value,
        "remain liable for": CanonicalPredicate.REMAINS_LIABLE_FOR.value,
        "are responsible for": CanonicalPredicate.REMAINS_LIABLE_FOR.value,
        "is responsible for": CanonicalPredicate.IS_RESPONSIBLE_FOR.value,
        "retain all books and records": CanonicalPredicate.REQUIRES_RECORD_RETENTION.value,
        "retain all records": CanonicalPredicate.REQUIRES_RECORD_RETENTION.value,
        "retain records for": CanonicalPredicate.REQUIRES_RECORD_RETENTION.value,
        "audit rights": CanonicalPredicate.HAS_AUDIT_VERIFICATION_RIGHT.value,
        "right to audit": CanonicalPredicate.HAS_AUDIT_VERIFICATION_RIGHT.value,
        "audit and verify compliance": CanonicalPredicate.HAS_AUDIT_VERIFICATION_RIGHT.value,
        "may suspend for breach": CanonicalPredicate.MAY_SUSPEND_FOR_BREACH.value,
        "suspend for breach": CanonicalPredicate.MAY_SUSPEND_FOR_BREACH.value,
        "may suspend or terminate the agreement": CanonicalPredicate.MAY_SUSPEND_FOR_BREACH.value,
        "may suspend or terminate": CanonicalPredicate.MAY_SUSPEND_FOR_BREACH.value,
        "prompt written notice": CanonicalPredicate.PROMPTLY_NOTIFIES_OF_BREACH.value,
        "promptly notify": CanonicalPredicate.PROMPTLY_NOTIFIES_OF_BREACH.value,
        "promptly notifies": CanonicalPredicate.PROMPTLY_NOTIFIES_OF_BREACH.value,
        "may assign": CanonicalPredicate.MAY_ASSIGN_AGREEMENT.value,
        "may not assign": CanonicalPredicate.RESTRICTS_ASSIGNMENT.value,
        "cannot assign": CanonicalPredicate.RESTRICTS_ASSIGNMENT.value,
        "assignment is restricted": CanonicalPredicate.RESTRICTS_ASSIGNMENT.value,
        "without prior written consent": CanonicalPredicate.RESTRICTS_ASSIGNMENT.value,
        "responsible for all taxes": CanonicalPredicate.REQUIRES_TAX_PAYMENT.value,
        "pay all applicable taxes": CanonicalPredicate.REQUIRES_TAX_PAYMENT.value,
        "confidentiality obligations survive": CanonicalPredicate.HAS_CONFIDENTIALITY_SURVIVAL.value,
        "survives termination": CanonicalPredicate.HAS_CONFIDENTIALITY_SURVIVAL.value,
        "governed by the laws": CanonicalPredicate.HAS_GOVERNING_LAW.value,
        "must_not_generate": CanonicalPredicate.PROHIBITS_GENERATION.value,
        "must not generate": CanonicalPredicate.PROHIBITS_GENERATION.value,
        "must_not_engage_in": CanonicalPredicate.PROHIBITS_ENGAGEMENT.value,
        "must not engage in": CanonicalPredicate.PROHIBITS_ENGAGEMENT.value,
        "must_not_facilitate": CanonicalPredicate.PROHIBITS_FACILITATION.value,
        "must not facilitate": CanonicalPredicate.PROHIBITS_FACILITATION.value,
        "must_not_misrepresent": CanonicalPredicate.PROHIBITS_MISREPRESENTATION.value,
        "must not misrepresent": CanonicalPredicate.PROHIBITS_MISREPRESENTATION.value,
        "must_not_make": CanonicalPredicate.PROHIBITS_CREATION.value,
        "must not make": CanonicalPredicate.PROHIBITS_CREATION.value,
        "cannot_make": CanonicalPredicate.PROHIBITS_CREATION.value,
        "cannot make": CanonicalPredicate.PROHIBITS_CREATION.value,
        "can_make": CanonicalPredicate.MAY_CREATE.value,
        "can make": CanonicalPredicate.MAY_CREATE.value,
        "cannot_make_automated_decisions_with_material_detrimental_impact_without_human_supervision_in_high_risk_domains": CanonicalPredicate.REQUIRES_HUMAN_OVERSIGHT_FOR_HIGH_RISK_AUTOMATED_DECISIONS.value,
        "obligation does not apply": CanonicalPredicate.EXCLUDES_INDEMNIFICATION_OBLIGATION.value,
        "will not apply": CanonicalPredicate.EXCLUDES_INDEMNIFICATION_OBLIGATION.value,
        "shall not apply": CanonicalPredicate.EXCLUDES_INDEMNIFICATION_OBLIGATION.value,
        "no obligation": CanonicalPredicate.EXCLUDES_INDEMNIFICATION_OBLIGATION.value,
        "terminate for convenience": CanonicalPredicate.MAY_TERMINATE_FOR_CONVENIENCE.value,
        "terminate for its convenience": CanonicalPredicate.MAY_TERMINATE_FOR_CONVENIENCE.value,
        "is stored securely until physical destruction": CanonicalPredicate.REQUIRES_SECURE_STORAGE_UNTIL_PHYSICAL_DESTRUCTION.value,
        "are recycled at a secure facility": CanonicalPredicate.REQUIRES_SECURE_RECYCLING_OF_RETIRED_STORAGE.value,
        "can_issue_deletion_requests_automatically": CanonicalPredicate.MAY_ISSUE_DELETION_REQUESTS_AUTOMATICALLY.value,
        "can issue deletion requests automatically": CanonicalPredicate.MAY_ISSUE_DELETION_REQUESTS_AUTOMATICALLY.value,
        "disclose reseller fees": CanonicalPredicate.REQUIRES_FEE_DISCLOSURE_CONSENT.value,
        "disclosure of reseller fees": CanonicalPredicate.REQUIRES_FEE_DISCLOSURE_CONSENT.value,
        "terminate for legal violation": CanonicalPredicate.MAY_TERMINATE_FOR_LEGAL_VIOLATION.value,
        "terminate for inactivity": CanonicalPredicate.MAY_TERMINATE_FOR_INACTIVITY_AFTER_NOTICE.value,
        "governed by the laws of": CanonicalPredicate.HAS_GOVERNING_LAW.value,
        "distinct and severable": CanonicalPredicate.HAS_SEVERABILITY_TERMS.value,
        "severability": CanonicalPredicate.HAS_SEVERABILITY_TERMS.value,
        "mutual indemnification": CanonicalPredicate.REQUIRES_MUTUAL_INDEMNIFICATION.value,
        "may use": CanonicalPredicate.HAS_PERMITTED_USE_SCOPE.value,
        "can use": CanonicalPredicate.HAS_PERMITTED_USE_SCOPE.value,
        "access": CanonicalPredicate.HAS_PERMITTED_USE_SCOPE.value,
        "has access": CanonicalPredicate.HAS_PERMITTED_USE_SCOPE.value,
        "provide technical support": "provides_technical_support",
        "support services": "provides_technical_support",
        "technical support": "provides_technical_support",
        "must provide information": CanonicalPredicate.MUST_PROVIDE_INFORMATION.value,
        "requested assistance and information": CanonicalPredicate.MUST_PROVIDE_INFORMATION.value,
        "delete": "must_delete_data",
        "must delete": "must_delete_data",
        "material breach": "may_terminate_for_material_breach_on_30_days_notice",
        "terminate for breach": "may_terminate_for_material_breach_on_30_days_notice",
        "terminate without cause": "may_terminate_without_cause",
        "taxes": CanonicalPredicate.REQUIRES_TAX_PAYMENT.value,
        "pay all applicable taxes": CanonicalPredicate.REQUIRES_TAX_PAYMENT.value,
        "responsible for all taxes": CanonicalPredicate.REQUIRES_TAX_PAYMENT.value,
        "remains liable": CanonicalPredicate.REMAINS_LIABLE_FOR.value,
        "remain liable": CanonicalPredicate.REMAINS_LIABLE_FOR.value,
    }

    @classmethod
    def is_canonical(cls, predicate: str) -> bool:
        """Checks if a predicate is a valid approved canonical predicate."""
        if not predicate:
            return False
        p_clean = predicate.strip().lower()
        if p_clean in cls.CANONICAL_PREDICATES:
            return True
        try:
            from app.taxonomy.registry import PredicateRegistryService
            return p_clean in PredicateRegistryService.get_instance()._predicates
        except Exception:
            return False

    @classmethod
    def is_disallowed_generic(cls, predicate: str) -> bool:
        """Checks if a predicate is a prohibited bare verb or generic token."""
        if not predicate:
            return True
        p_clean = predicate.strip().lower()
        return (
            p_clean in cls.DISALLOWED_GENERIC_VERBS
            or p_clean.isdigit()
            or len(p_clean) <= 1
        )

    @classmethod
    def normalize_predicate(cls, raw_pred: str) -> Tuple[str, bool]:
        """
        Normalizes a raw predicate verb phrase into an approved canonical predicate.
        Returns:
            (canonical_predicate, is_canonical)
        """
        if not raw_pred:
            return "", False

        cleaned = raw_pred.strip().lower()

        # 1. Direct registry hit (checks both CanonicalPredicate and versioned taxonomy registry)
        if cls.is_canonical(cleaned):
            return cleaned, True

        # 2. Known raw phrase mapping (check both raw token and space-separated phrase)
        if cleaned in cls.RAW_PHRASE_MAPPINGS:
            return cls.RAW_PHRASE_MAPPINGS[cleaned], True

        cleaned_spaced = cleaned.replace("_", " ").strip()
        if cleaned_spaced in cls.RAW_PHRASE_MAPPINGS:
            return cls.RAW_PHRASE_MAPPINGS[cleaned_spaced], True

        for phrase, mapped in cls.RAW_PHRASE_MAPPINGS.items():
            if phrase in cleaned or phrase in cleaned_spaced:
                return mapped, True

        # 3. Disallowed generic token
        if cls.is_disallowed_generic(cleaned):
            return cleaned, False

        # 4. Unknown but syntactically valid predicate
        return cleaned, False

    CATCH_ALL_PREDICATES: Set[str] = {
        "has_validity_rule",
        "has_summary",
        "governs_contract_validity",
        "complies_with",
        "specifies_governing_rule",
    }

    DEPRECATED_PREDICATES: Set[str] = {
        "cancel",
        "scheduled",
        "appeal",
        "defines",
        "specifies",
        "cover",
        "covers",
        "return",
        "returns",
        "issue",
        "start",
        "verify",
        "override",
        "has_refund",
        "have",
        "has",
    }

    TABLE_HEADER_BINDINGS = {
        "return window": "has_return_window",
        "typical duration": "has_posting_duration",
        "refund speed": "has_refund_processing_duration",
        "return label cost": "has_return_label_cost",
        "original shipping refunded?": "has_return_shipping_rule",
        "original shipping refunded": "has_return_shipping_rule",
        "can it be cancelled?": "has_cancellation_eligibility",
        "can it be cancelled": "has_cancellation_eligibility",
        "warranty period": "has_warranty_period",
        "remedy": "has_warranty_remedy",
        "required?": "must_provide_information",
        "required": "must_provide_information",
        "example": "has_example_value",
        "trigger": "has_escalation_trigger",
        "action": "requires_action",
        "owner": "has_process_owner",
        "target": "has_target_duration",
        "maximum": "has_maximum_duration",
        "recovery": "has_recovery_action",
        "rate": "has_mileage_rate",
        "per": "has_limit_period",
        "meaning": "has_definition",
        "typical resolution": "has_typical_resolution",
        "code (example)": "has_definition",
        "level": "has_trigger",
    }

    @classmethod
    def get_predicate_class(cls, predicate: str) -> str:
        """
        Classifies a predicate into:
        - 'canonical'
        - 'alias'
        - 'catch_all'
        - 'deprecated'
        - 'invalid'
        """
        p_clean = (predicate or "").strip().lower()
        if p_clean in cls.CATCH_ALL_PREDICATES:
            return "catch_all"
        if p_clean in cls.DEPRECATED_PREDICATES or p_clean in cls.DISALLOWED_GENERIC_VERBS:
            return "deprecated"
        if p_clean in cls.CANONICAL_PREDICATES:
            return "canonical"
        try:
            from app.taxonomy.registry import PredicateRegistryService
            if p_clean in PredicateRegistryService.get_instance()._predicates:
                return "canonical"
        except Exception:
            pass
        if p_clean in cls.RAW_PHRASE_MAPPINGS:
            return "alias"
        return "invalid"

    @classmethod
    def bind_table_header_to_predicate(cls, header: str) -> Optional[str]:
        """
        Derives an approved canonical typed predicate directly from a table column header.
        """
        h_clean = (header or "").strip().lower()
        return cls.TABLE_HEADER_BINDINGS.get(h_clean)

    @classmethod
    def validate_table_header_predicate_match(cls, header: str, predicate: str) -> bool:
        """
        Validates that a predicate extracted from a table matches the governing column header.
        """
        expected = cls.bind_table_header_to_predicate(header)
        if not expected:
            return True
        p_clean = (predicate or "").strip().lower()
        if expected == p_clean:
            return True
        # Allow related temporal specializations
        if expected in ("has_posting_duration", "has_posting_sla_estimate", "has_refund_processing_duration"):
            return p_clean in ("has_posting_duration", "has_posting_sla_estimate", "has_stage_duration", "has_refund_processing_duration")
        if expected in ("must_provide_information", "is_required_for_refund_request"):
            return p_clean in ("must_provide_information", "is_required_for_refund_request", "must_provide_evidence")
        return False
