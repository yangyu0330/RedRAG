"""Controlled target defect; the fixed handler checks the account's roles."""

from experiments.m2_workspace.publication_app import PublicationHandler


class DefectivePublicationHandler(PublicationHandler):
    def _permitted(self, roles, boundary):
        return True
