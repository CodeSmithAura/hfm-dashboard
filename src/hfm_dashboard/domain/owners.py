"""Typed model of owners.yaml: who receives the notices for each component."""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from hfm_dashboard.domain.rules import CERTIFICATES, Rules

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _email(value: str) -> str:
    if not _EMAIL.match(value):
        raise ValueError("not an email address")
    return value


Email = Annotated[str, AfterValidator(_email)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Contacts(_Strict):
    owners: list[Email] = Field(min_length=1)
    managers: list[Email] = Field(default_factory=list)


class OwnersConfig(_Strict):
    monitoring_team: list[Email] = Field(min_length=1)
    default: Contacts | None = None
    components: dict[str, Contacts] = Field(default_factory=dict)
    certificates: dict[str, Contacts] = Field(default_factory=dict)   # certificate name -> owners (Q66)

    def contacts_for(self, component: str) -> Contacts | None:
        return self.components.get(component, self.default)

    def contacts_for_certificate(self, certificate: str, components: list[str]) -> Contacts | None:
        """Listed owners of the certificate; else the owners of the components it counts for (merged,
        in order); None when neither gives anybody (the caller then uses the monitoring team)."""
        if certificate in self.certificates:
            return self.certificates[certificate]
        owners: list[str] = []
        managers: list[str] = []
        for cid in components:
            c = self.contacts_for(cid)
            if c is not None:
                owners += [a for a in c.owners if a not in owners]
                managers += [a for a in c.managers if a not in managers]
        return Contacts(owners=owners, managers=managers) if owners else None


def check_against_rules(owners: OwnersConfig, rules: Rules) -> list[str]:
    problems = [f"components.{cid}: no such component in rules.yaml"
                for cid in owners.components if cid not in rules.components]
    problems += [f"certificates.{name}: unknown certificate (known: {', '.join(CERTIFICATES)})"
                 for name in owners.certificates if name not in CERTIFICATES]
    if owners.default is None:
        problems += [f"components: no owners for enabled component {cid} (and no default)"
                     for cid in rules.enabled_components() if cid not in owners.components]
    return problems
