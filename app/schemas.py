from typing import Literal, Optional, List, Union
from pydantic import BaseModel, Field, ConfigDict


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=False)


# ---------- Classifier ----------
class ClassifierOut(_Base):
    intent: Literal["enquiry", "quotation_extraction", "quotation_generation", "query", "ignore"]
    rfq_number: Optional[str] = None
    has_quotation: bool = False
    has_query: bool = False
    customer_email: Optional[str] = None
    customer_name: Optional[str] = None
    notes: Optional[str] = None


# ---------- Enquiry extraction ----------
class EnquiryProduct(_Base):
    brand: Optional[str] = None
    model: Optional[str] = None
    product_ref_norm: Optional[str] = None
    quantity: Optional[int] = None
    notes: Optional[str] = None


class EnquiryOut(_Base):
    rfq_number: Optional[str] = None
    customer_email: Optional[str] = None
    customer_name: Optional[str] = None
    subject: Optional[str] = None
    products: List[EnquiryProduct] = []
    requested_delivery: Optional[str] = None
    special_instructions: Optional[str] = None


# ---------- Supplier-quote extraction ----------
class SupplierItem(_Base):
    brand: Optional[str] = None
    model: str
    product_ref_norm: str
    quantity: int = 0
    price: float = 0.0
    total_price: float = 0.0
    currency: Optional[str] = None
    delivery_time: Optional[str] = None
    condition: Optional[str] = None
    warranty: Optional[str] = None
    origin: Optional[str] = None
    weight_kg_per_unit: Optional[float] = None
    valid_until: Optional[str] = None
    confidence: float = 0.5


class SupplierQuoteOut(_Base):
    rfq_number: Optional[str] = None
    supplier: str
    supplier_address: Optional[str] = None
    supplier_country: Optional[str] = None
    items: List[SupplierItem] = []


# ---------- Generation selection (LLM picks suppliers; Python does math) ----------
class LineAssignment(_Base):
    enquiry_product_ref_norm: str
    enquiry_qty: int
    chosen_supplier: str
    chosen_supplier_quote_id: Optional[str] = None
    chosen_product_ref_norm: str
    is_replacement: bool = False
    reason: str


class ClarificationQuestion(_Base):
    question: str
    reason: str
    options: Optional[List[str]] = None


class FxOverride(_Base):
    currency: str
    rate_to_aed: float


class LineOverride(_Base):
    product_ref_norm: str
    margin_pct: Optional[float] = None
    discount_pct: Optional[float] = None
    fixed_unit_sell_aed: Optional[float] = None
    force_supplier: Optional[str] = None
    note: Optional[str] = None


class Overrides(_Base):
    fx_overrides: List[FxOverride] = []
    suppress_supplier_side_shipping: bool = False
    suppress_customer_side_shipping: bool = False
    force_shipping_amount_aed: Optional[float] = None
    line_overrides: List[LineOverride] = []
    minimum_margin_pct: Optional[float] = None
    maximum_discount_pct: Optional[float] = None
    note: Optional[str] = None


class SelectionOut(_Base):
    rfq_number: str
    customer_type: Literal["trading", "non-trading"] = "non-trading"
    customer_country_zone: Literal["UAE", "GCC", "INTERNATIONAL"] = "UAE"
    user_specified_profit_pct: Optional[float] = None
    user_specified_discount_pct: Optional[float] = None
    emergency: bool = False
    weight_kg_total: Optional[float] = None
    assignments: List[LineAssignment] = []
    status: Literal["ok", "needs_clarification", "needs_review"] = "ok"
    clarification_questions: List[ClarificationQuestion] = []
    narrative: Optional[str] = None  # short summary; full math comes from Python
    overrides: Overrides = Overrides()
    applied_override_log: List[str] = []  # plain-English description of overrides spotted in email


# ---------- Query ----------
class VerifierIssue(_Base):
    severity: Literal["info", "warning", "error"]
    category: str  # free-form label, e.g. supplier_choice, policy_compliance, matching, escalation, quantities
    detail: str


class VerifierOut(_Base):
    verdict: Literal["approved", "regenerate", "needs_clarification"]
    issues: List[VerifierIssue] = []
    regenerate_hint: Optional[str] = None  # what to tell the selector on retry
    clarification_questions: List[ClarificationQuestion] = []


class QueryOut(_Base):
    answer_html: str
    needs_more_info: bool = False
    missing_info: List[str] = []
