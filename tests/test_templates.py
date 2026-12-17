"""Tests for template payload construction and the campaign_service
orchestration around it (mocked WATI + IndiHomes clients, no live
calls)."""
import pytest

from models.lead import Lead
from models.property import Property
from services import campaign_service, template_service
from utils import sent_template_store
from utils.constants import CampaignStatus


def test_build_template_payload_shape():
    """Parameter "name" fields must be "1"/"2" (positional), matching
    the approved template's {{1}}/{{2}} placeholders - confirmed
    against the real WATI API on 3 Aug 2026 (descriptive labels like
    "name"/"project_name" produced a generic "blank text" error on
    every send, since nothing matched the numbered placeholders)."""
    lead = Lead(_id="1", phone="919876543210", lead_source="Housing.com", name="Priya")
    prop = Property(project_code="ETH-ORO-01", project_name="Ethics Orovia")
    payload = template_service.build_template_payload(lead, prop)
    assert payload["phone"] == "919876543210"
    assert payload["template_name"]
    names = {p["name"] for p in payload["parameters"]}
    assert names == {"1", "2"}


class FakeIndihomesClient:
    def __init__(self, project=None, raise_on_update=False):
        self._project = project
        self._raise_on_update = raise_on_update
        self.updated_with = None

    async def fetch_project(self, project_code):
        return self._project

    async def fetch_project_by_name(self, project_name):
        return self._project

    async def update_lead(self, lead_id, payload):
        if self._raise_on_update:
            raise RuntimeError("backend unavailable")
        self.updated_with = (lead_id, payload)
        return {"ok": True}


class FakeWatiClient:
    def __init__(self, raise_on_send=False):
        self._raise_on_send = raise_on_send
        self.sent = None

    async def send_template(self, phone, template_name, parameters):
        if self._raise_on_send:
            raise RuntimeError("wati unavailable")
        self.sent = (phone, template_name, parameters)
        return {"result": "success"}



@pytest.fixture(autouse=True)
def temp_sent_template_store(tmp_path, monkeypatch):
    fake_path = tmp_path / "sent_templates.json"
    monkeypatch.setattr(sent_template_store, "_SENT_TEMPLATES_PATH", str(fake_path))
    yield fake_path

@pytest.fixture(autouse=True)
def fake_email_client(monkeypatch):
    """process_lead() may call notify_advisor() directly (the
    no-project-data safety net) without an injectable override - patch
    the real email client so no test here can hit Brevo for real."""
    class _Fake:
        def __init__(self):
            self.sent = []

        def send(self, to, cc, subject, body):
            self.sent.append((to, cc, subject, body))
            return True

    fake = _Fake()
    monkeypatch.setattr("services.notify_service.get_email_client", lambda: fake)
    return fake


@pytest.mark.asyncio
async def test_process_lead_success_path():
    lead = Lead(_id="1", phone="919876543210", lead_source="Housing.com", projectCode="ETH-ORO-01")
    indihomes = FakeIndihomesClient(project={"projectCode": "ETH-ORO-01", "projectName": "Ethics Orovia"})
    wati = FakeWatiClient()

    record = await campaign_service.process_lead(lead, indihomes, wati)

    assert record.status == CampaignStatus.TEMPLATE_SENT
    assert wati.sent[0] == "919876543210"
    assert indihomes.updated_with[0] == "1"


@pytest.mark.asyncio
async def test_process_lead_puts_the_project_on_the_wati_contact():
    """The View Details flow sends {{project_name}} back to the server. A
    contact without the attribute printed the literal placeholder (17 Dec
    2026), so every send sets it to the project the template named."""
    class RecordingWati(FakeWatiClient):
        def __init__(self):
            super().__init__()
            self.attributes = None

        async def update_contact_attributes(self, phone, attributes):
            self.attributes = (phone, attributes)
            return {"result": True}

    lead = Lead(_id="3", phone="919876543212", lead_source="Meta", projectName="Godrej Reserve")
    indihomes = FakeIndihomesClient(project={"projectName": "INV_KE_900", "displayName": "Godrej Reserve"})
    wati = RecordingWati()

    record = await campaign_service.process_lead(lead, indihomes, wati)

    assert record.status == CampaignStatus.TEMPLATE_SENT
    phone, attrs = wati.attributes
    assert phone == "919876543212"
    assert attrs["project_name"] == "Godrej Reserve"
    assert attrs["last_campaign_template"] == wati.sent[1]


@pytest.mark.asyncio
async def test_process_lead_remembers_the_project_names_for_propog_view_details():
    """POST /property-detail-propog finds the project on propOG by name,
    so the send records the lead's own project name first, then the
    catalogue's display name."""
    from services import campaign_context

    lead = Lead(_id="2", phone="919876543211", lead_source="Meta", projectName="Godrej Reserve")
    indihomes = FakeIndihomesClient(project={"projectName": "INV_KE_900", "displayName": "Godrej Reserve Kandivali"})
    wati = FakeWatiClient()

    record = await campaign_service.process_lead(lead, indihomes, wati)

    assert record.status == CampaignStatus.TEMPLATE_SENT
    assert campaign_context.get_project_names("919876543211") == ["Godrej Reserve", "Godrej Reserve Kandivali"]


@pytest.mark.asyncio
async def test_process_lead_notifies_advisor_when_property_unresolved(fake_email_client):
    """CHANGED 3 Sep 2026 - this used to assert RETRYING.

    resolve_property returns None only when every lookup ANSWERED
    SUCCESSFULLY and had no match; a transport/HTTP failure raises
    instead (still RETRYING - see
    test_process_lead_marks_retry_on_wati_failure below, which keeps
    that path covered). So None means the project genuinely isn't in
    the catalogue, which retrying an identical lookup 3 more times over
    ~80 minutes cannot fix. Straight to a human instead."""
    lead = Lead(_id="1", phone="919876543210", lead_source="Housing.com", projectCode="MISSING")
    indihomes = FakeIndihomesClient(project=None)
    wati = FakeWatiClient()

    record = await campaign_service.process_lead(lead, indihomes, wati)

    assert record.status == CampaignStatus.ADVISOR_NOTIFIED
    assert record.attempts == 0
    assert len(fake_email_client.sent) == 1


@pytest.mark.asyncio
async def test_process_lead_notifies_advisor_when_no_project_data_at_all(fake_email_client):
    lead = Lead(_id="1", phone="919876543210", lead_source="Housing.com")  # no projectCode, no projectName
    indihomes = FakeIndihomesClient(project=None)
    wati = FakeWatiClient()

    record = await campaign_service.process_lead(lead, indihomes, wati)

    assert record.status == CampaignStatus.ADVISOR_NOTIFIED
    assert len(fake_email_client.sent) == 1


@pytest.mark.asyncio
async def test_process_lead_marks_retry_on_wati_failure():
    lead = Lead(_id="1", phone="919876543210", lead_source="Housing.com", projectCode="ETH-ORO-01")
    indihomes = FakeIndihomesClient(project={"projectCode": "ETH-ORO-01", "projectName": "Ethics Orovia"})
    wati = FakeWatiClient(raise_on_send=True)

    record = await campaign_service.process_lead(lead, indihomes, wati)

    assert record.status == CampaignStatus.RETRYING
    assert "wati unavailable" in record.last_error


@pytest.mark.asyncio
async def test_process_generic_lead_sends_generic_template_no_property_lookup():
    lead = Lead(_id="1", phone="919876543210", lead_source="Ethics Orovia EOI Malad W v2 2907", name="Priya")
    indihomes = FakeIndihomesClient(project=None)  # would fail if property lookup were ever attempted
    wati = FakeWatiClient()

    record = await campaign_service.process_generic_lead(lead, indihomes, wati)

    assert record.status == CampaignStatus.TEMPLATE_SENT
    assert wati.sent[1] == "campaign_generic_intro"
    # "1" (positional) matching the approved template's {{1}} - see
    # test_build_template_payload_shape's docstring for why.
    assert wati.sent[2] == [{"name": "1", "value": "Priya"}]
    assert indihomes.updated_with[0] == "1"


@pytest.mark.asyncio
async def test_process_generic_lead_marks_retry_on_wati_failure():
    lead = Lead(_id="1", phone="919876543210", lead_source="Meta Ads - Diwali", name="Priya")
    indihomes = FakeIndihomesClient(project=None)
    wati = FakeWatiClient(raise_on_send=True)

    record = await campaign_service.process_generic_lead(lead, indihomes, wati)

    assert record.status == CampaignStatus.RETRYING
