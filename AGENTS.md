# Frontend contributors

Before changing anything users see in `web/` or `frontend/`, read [DESIGN.md](DESIGN.md).
Use the canonical semantic tokens in `web/controls.css`; do not create a second theme for React.
Keep the original route's permissions, actions and failure states intact. Record the relevant viewport, keyboard,
reduced-motion and synthetic-data checks in the pull request. A unit test is not a visual check.
