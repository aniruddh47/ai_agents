# Testing and QA Agent

Mantis supplies testing and QA through `backend.services.autonomous_testing_service.AutonomousTestingService`.
After a source edit is applied, the VS Code extension requests a test proposal, presents the generated test-file diff for approval, and runs the approved tests. The `Mantis: Generate Tests for Active File` command uses the same approval-gated workflow for code that already exists.

Test files are never written or executed until the user accepts their proposal.

