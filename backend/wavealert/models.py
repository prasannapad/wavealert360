import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

Name = Annotated[str, Field(min_length=1, max_length=160)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TenantCreate(Model):
    name: Name


class SiteCreate(Model):
    tenantId: UUID
    name: Name
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)


class DeviceCreate(Model):
    manufacturerSerial: str | None = Field(default=None, min_length=1, max_length=100)
    factoryMac: str

    @field_validator("factoryMac")
    @classmethod
    def mac_address(cls, value):
        if not re.fullmatch(r"[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}", value):
            raise ValueError("Use six hexadecimal octets separated by colons.")
        return value.upper()


class Assignment(Model):
    siteId: UUID | None
    position: str = Field(default="", max_length=200)
    expectedVersion: int = Field(ge=1)


class AccessGrant(Model):
    objectId: UUID
    displayName: Name
    role: Literal["PlatformAdmin", "Operator"]
    tenantId: UUID | None = None
    siteId: UUID | None = None


class Acknowledgement(Model):
    reason: str = Field(min_length=3, max_length=500)


class PolicyDraft(Model):
    expectedVersion: int = Field(ge=0)
    document: dict = Field(max_length=100)


class WarningControlVersion(Model):
    expectedVersion: int = Field(ge=0)
    expectedDeviceVersion: int = Field(ge=1)


class WarningOverride(WarningControlVersion):
    color: Literal["RED", "YELLOW", "GREEN"]
    reason: str = Field(min_length=3, max_length=500)
    expiresAt: AwareDatetime


class Outputs(Model):
    red: bool = Field(strict=True)
    yellow: bool = Field(strict=True)
    green: bool = Field(strict=True)


class CheckIn(Model):
    bootId: UUID
    firmwareVersion: str = Field(min_length=1, max_length=80)
    appliedVersion: int | None = Field(default=None, ge=0)
    reportedMode: Literal["COMMISSIONING", "BENCH_TEST", "FAULT"]
    outputs: Outputs
    faults: list[Annotated[str, Field(max_length=200)]] = Field(default_factory=list, max_length=20)
