# Frontend standard (React 19, TypeScript strict, Vite)

## Stack
| Concern | Choice |
|---|---|
| UI kit | Tailwind CSS + shadcn/ui (components owned in repo) |
| Server state | TanStack Query, one query-key factory per feature |
| Routing | React Router v7 |
| API types | `openapi-typescript` from the FastAPI OpenAPI into `src/types/api.gen.ts` (never hand-edited) |
| Forms | react-hook-form + Zod |
| Client state | React state; Zustand only if truly needed |
| Tests | Vitest + Testing Library + MSW; Playwright smoke |
| Lint / format | ESLint (typescript-eslint strict, react-hooks, jsx-a11y, boundaries) + Prettier |

## Layout
```
frontend/src/
  app/                 main.tsx, providers, router
  features/<feature>/  api/ (query hooks), components/, hooks/, types.ts, index.ts (public surface)
    incidents/ runs/ approvals/ replay/ evals/
  components/ui/       shadcn components
  components/common/   DataTable, Card, Select, PageHeader, StatusBadge, EmptyState, ...
  lib/                 api client, SSE client, utils
  config/  constants/  styles/ (tokens)
  types/api.gen.ts
```

## Rules
- Features import each other only through `index.ts` (boundaries lint).
- Components never call `fetch`. Data comes from the feature's query hooks; **one hook per endpoint**, no duplicate
  client functions.
- Function components, named exports, `.tsx` ≤ 250 lines, no `any`. Default exports only for route modules.
- **Consistency:** every table is `DataTable`, every dropdown `Select`, every panel `Card`, every status
  `StatusBadge`. Raw `<table>` / `<select>` are banned inside `features/` (lint).
- Only design-token sizes and colors. Arbitrary Tailwind values (`text-[13px]`, `bg-[#123456]`) and inline hex are
  banned (lint).
- UI text lives in constants. Real `<button>`, `<a>`, `<label>`; jsx-a11y clean; contrast ≥ 4.5:1.
- Status is never color-only: always a text label plus a dot or icon.
- Same comment rules as the backend.

Bad / good:
```tsx
// bad: raw table, inline fetch, arbitrary size
const [rows, setRows] = useState([]);
useEffect(() => { fetch("/api/v1/incidents").then(r => r.json()).then(setRows); }, []);
return <table className="text-[13px]">…</table>;

// good: feature hook + shared DataTable
const { data, isPending } = useIncidents(filters);
return <DataTable columns={incidentColumns} data={data?.items ?? []} isLoading={isPending} />;
```

## Theme: A "Graphite Signal" dark (default) + B "Clear Ocean" light, user toggle
Implemented as shadcn CSS variables (tweakcn-compatible) in `src/styles/`.

| Token | Dark (A) | Light (B) |
|---|---|---|
| background | `#0B0D10` | `#F6F8FA` |
| surface / card | `#14171C` | `#FFFFFF` |
| surface-muted (table head) | `#101318` | `#F1F4F7` |
| border | `#232831` | `#E2E7EC` |
| input border | `#2C323C` | `#CDD5DD` |
| text | `#E6E8EB` | `#0F1A24` |
| text-secondary | `#C9CED6` | `#33414E` |
| text-muted | `#9BA3AF` | `#5B6875` |
| primary (buttons, white text) | `#5E63E6` | `#0B7A6E` |
| primary on dark surfaces (links, icons) | `#A5A9FF` / `#7C83FF` | `#0B6B61` |
| critical (dot / text / bg) | `#FF6B5E` / `#FF9B91` / `#3A1A1C` | `#D92D20` / `#B42318` / `#FDECEA` |
| warning (dot / text / bg) | `#F5B544` / `#F7C96B` / `#3A2E12` | `#E5A11B` / `#93500B` / `#FEF4E2` |
| healthy | `#3CCB7F` | `#16A34A` |

- Fonts: **Inter** (UI), **JetBrains Mono** (IDs, code, logs).
- Type scale: 12 / 14 (body, tables) / 16 / 20 / 24 / 30. Tables and form controls use 14.
- Radius 8 px (inputs, buttons), 12 px (cards).
- Hex values appear only in the token files; components use the token classes.

## Before a PR
`npm run lint && npm run typecheck && npm run test && npm run build`; regenerate `api.gen.ts` when the API changed.
