import { Link, useLocation } from "react-router";
import { EmptyState } from "../components/index.ts";

export default function NotFound() {
  const { pathname } = useLocation();
  return (
    <div className="page">
      <h1 className="page-title">Page not found</h1>
      <EmptyState
        className="mt-6"
        title={`Nothing lives at ${pathname}`}
        action={<><Link className="btn btn-primary" to="/">Go to overview</Link><Link className="btn" to="/library">Browse the library</Link></>}
      >
        The link may be from an older version of this dashboard. Press Ctrl+K (⌘K on a Mac) to search for a paper, dataset or page.
      </EmptyState>
    </div>
  );
}
