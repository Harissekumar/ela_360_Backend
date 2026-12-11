"""Response models for bill-photo extraction (Scan a Bill).

The endpoint is read-only: it returns what it read from the photo for the
farmer to check in the app. It never writes to the database.

Each item is one ENTRY of the tested `extract_farm_bill` output
(app/ai_pipeline/extraction_schema.json): one entry per expense category
on the bill, with the model's confidence and the fields it inferred.
"""
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class BillItemCategory(str, Enum):
    """The Add Expense category an entry maps to.

    The pipeline schema says category="spraying" + spraySubType; the app
    keeps pesticide and fungicide as separate categories.
    """

    fertilizer = "fertilizer"
    pesticide = "pesticide"
    fungicide = "fungicide"
    tools = "tools"
    other = "other"


class BillReadStatus(str, Enum):
    success = "success"        # every entry read with high confidence and the total found
    incomplete = "incomplete"  # read, but something needs the farmer's check
    failed = "failed"          # nothing usable (not a bill, too blurred)


class _Camel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")


class BillItem(_Camel):
    category: Optional[BillItemCategory] = None
    # The pipeline's own category value (fertilizer, spraying, tools, ...).
    pipeline_category: Optional[str] = Field(None, alias="pipelineCategory")
    spray_sub_type: Optional[str] = Field(None, alias="spraySubType")
    product_name: Optional[str] = Field(None, alias="productName")
    product_note: Optional[str] = Field(None, alias="productNote")
    brand: Optional[str] = None
    product_type: Optional[str] = Field(None, alias="productType")
    specifications: Optional[str] = None
    quantity: Optional[float] = None
    unit: Optional[str] = None
    unit_price: Optional[float] = Field(None, alias="unitPrice")
    # The printed line total (Total column), as on the bill.
    line_amount: Optional[float] = Field(None, alias="lineAmount")
    # The line's share of what was actually paid: lineAmount with a bill-
    # level discount shared in proportion (equal to lineAmount when none).
    paid_amount: Optional[float] = Field(None, alias="paidAmount")
    pack_size: Optional[str] = Field(None, alias="packSize")
    hsn_code: Optional[str] = Field(None, alias="hsnCode")
    gst_percent: Optional[float] = Field(None, alias="gstPercent")
    gross_amount: Optional[float] = Field(None, alias="grossAmount")
    amount_confidence: Optional[str] = Field(None, alias="amountConfidence")
    category_confidence: Optional[str] = Field(None, alias="categoryConfidence")
    fertilizer_method: Optional[str] = Field(None, alias="fertilizerMethod")
    note: Optional[str] = None
    original_text: Optional[str] = Field(None, alias="originalText")
    inferred_fields: List[str] = Field(default_factory=list, alias="inferredFields")


class BillExtractionResponse(_Camel):
    status: BillReadStatus
    bill_id: str = Field(alias="billId")
    bill_type: Optional[str] = Field(None, alias="billType")
    source_language: Optional[str] = Field(None, alias="sourceLanguage")
    shop_name: Optional[str] = Field(None, alias="shopName")
    shop_address: Optional[str] = Field(None, alias="shopAddress")
    bill_number: Optional[str] = Field(None, alias="billNumber")
    bill_date: Optional[str] = Field(None, alias="billDate")
    bill_date_as_written: Optional[str] = Field(None, alias="billDateAsWritten")
    bill_total: Optional[float] = Field(None, alias="billTotal")
    lines_total: Optional[float] = Field(None, alias="linesTotal")
    discount: Optional[float] = None
    round_off: Optional[float] = Field(None, alias="roundOff")
    gst_total: Optional[float] = Field(None, alias="gstTotal")
    items: List[BillItem] = Field(default_factory=list)
    fields_needing_review: List[str] = Field(default_factory=list, alias="fieldsNeedingReview")
    model: Optional[str] = None
