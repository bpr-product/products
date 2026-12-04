# AI Assistant & External Integrations

Private source review collection for four features: AI assistant, QuickBooks Online, EagleView, and ABC Supply.

**Not authorized for public distribution by this extraction.** Original copyright and proprietary notices remain. No license is granted. See [REVIEW.md](REVIEW.md) for scope, changes, limitations and checks.

## Layout

- `frontend/src/pages/Chatbot/`: assistant UI and related components
- `frontend/src/pages/AdminTemplates/integrations/`: QuickBooks and ABC Supply UI
- `frontend/src/components/eagleview/`: focused measurement UI adapter
- `frontend/src/services/`: selected provider and assistant API clients
- `backend/python/`: integration gateway, service logic, repositories, and focused tests
- `backend/java/`: selected Java API, credential, and mapping classes

This is an extraction, not a standalone build. Shared host APIs, database schemas, authentication and configuration, UI dependencies, and the separate AI navigation-agent service must be supplied or independently replaced before use. No live credentials, data dumps or deployment configuration are included.
