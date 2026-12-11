import { useState } from "react";
import { GitPanel } from "./GitPanel";
import { GitHubPanel } from "./GitHubPanel";
import type { View } from "../types/models";

type PanelTab = "changes" | "github";

export function SourceControlPanel({
  view,
  onOpen,
  onOpenWorkspace,
}: {
  view: View;
  onOpen: (path: string) => void;
  onOpenWorkspace: (path?: string) => Promise<void>;
}) {
  const [activeTab, setActiveTab] = useState<PanelTab>(view === "github" ? "github" : "changes");

  return (
    <section className="source-control-workbench">
      <div className="source-control-tabs" role="tablist" aria-label="Source control views">
        <button
          className={activeTab === "changes" ? "active" : ""}
          role="tab"
          aria-selected={activeTab === "changes"}
          onClick={() => setActiveTab("changes")}
        >
          Changes
        </button>
        <button
          className={activeTab === "github" ? "active" : ""}
          role="tab"
          aria-selected={activeTab === "github"}
          onClick={() => setActiveTab("github")}
        >
          GitHub
        </button>
      </div>
      <div className="source-control-tab-content">
        {activeTab === "changes"
          ? <GitPanel onOpen={onOpen} />
          : <GitHubPanel onOpenWorkspace={onOpenWorkspace} />}
      </div>
    </section>
  );
}
