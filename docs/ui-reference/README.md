# Legacy UI reference captures

Legacy screenshots were captured locally from `/?ui=legacy` on 2026-11-16 against an isolated synthetic account. React screenshots use the test-only `production-preview.html` route with in-memory SVG data. The full-app test address is `http://127.0.0.1:5174/full-preview.html`; all app sections use a mock API and synthetic data, without a real account session, production requests, or generated images.

| Screen | Desktop | Mobile | Reference points |
|---|---|---|---|
| Production | [legacy-production-desktop.png](./legacy-production-desktop.png), 1440×900; [production-react-desktop.png](./production-react-desktop.png), 1280×800 | [legacy-production-mobile.png](./legacy-production-mobile.png), 390×844; [production-react-mobile.png](./production-react-mobile.png), 390×844 | Reference and React build share a large media canvas, compact mode/history controls, and bottom composer. React references include a test-only synthetic history. |
| History drawer | [production-react-history-desktop.png](./production-react-history-desktop.png), 1280×800 | [production-react-history-mobile.png](./production-react-history-mobile.png), 390×844 | React drawer with synthetic items; the legacy mobile history capture is unavailable because the active legacy session was signed out, so no unauthenticated image is presented as a reference. |
| App navigation drawer | [production-react-menu-desktop.png](./production-react-menu-desktop.png), 1440×900 | [production-react-menu-mobile.png](./production-react-menu-mobile.png), 390×844 | Shared navigation opens from the right; desktop is a width-adjustable side panel and mobile fills the viewport. Captures use the synthetic full-app preview. |
| Chat | [legacy-chat-desktop.png](./legacy-chat-desktop.png), 1440×900 CSS viewport | [legacy-chat-mobile.png](./legacy-chat-mobile.png), 390×844 CSS viewport | Desktop conversation rail and centered empty state; mobile conversation menu, centered suggestions, compact bottom input. |

PNG dimensions match their listed CSS viewport sizes.