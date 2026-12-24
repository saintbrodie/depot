import React from 'react';
import { ChevronDown, ChevronRight, Folder, FolderOpen } from 'lucide-react';
import { FolderTreeNode } from '../types';

interface Props {
  nodes: FolderTreeNode[];
  activeFolder: string;
  expanded: Set<string>;
  onToggleExpand: (path: string) => void;
  onSelectFolder: (path: string | null) => void;
}

const TreeBranch: React.FC<{
  nodes: FolderTreeNode[];
  depth: number;
  activeFolder: string;
  expanded: Set<string>;
  onToggleExpand: (path: string) => void;
  onSelectFolder: (path: string | null) => void;
}> = ({ nodes, depth, activeFolder, expanded, onToggleExpand, onSelectFolder }) => {
  return (
    <>
      {nodes.map((node) => {
        const hasChildren = Boolean(node.children && node.children.length > 0);
        const isExpanded = expanded.has(node.path);
        const isActive = activeFolder.toLowerCase() === node.path.toLowerCase();
        return (
          <div key={node.path}>
            <div
              className={`folder-tree-row ${isActive ? 'active' : ''}`}
              style={{ paddingLeft: 4 + depth * 13 }}
            >
              {hasChildren ? (
                <button
                  type="button"
                  className="folder-tree-toggle"
                  aria-label={isExpanded ? `Collapse ${node.name}` : `Expand ${node.name}`}
                  aria-expanded={isExpanded}
                  onClick={(e) => {
                    e.stopPropagation();
                    onToggleExpand(node.path);
                  }}
                >
                  {isExpanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                </button>
              ) : (
                <span className="folder-tree-spacer" aria-hidden="true" />
              )}
              <button
                type="button"
                className="folder-tree-btn"
                title={node.path}
                aria-pressed={isActive}
                onClick={() => onSelectFolder(isActive ? null : node.path)}
              >
                {isActive || isExpanded ? (
                  <FolderOpen size={13} className="folder-tree-icon" />
                ) : (
                  <Folder size={13} className="folder-tree-icon" />
                )}
                <span className="folder-tree-label">{node.name}</span>
                <span className="filter-count">{node.asset_count.toLocaleString()}</span>
              </button>
            </div>
            {hasChildren && isExpanded && (
              <TreeBranch
                nodes={node.children!}
                depth={depth + 1}
                activeFolder={activeFolder}
                expanded={expanded}
                onToggleExpand={onToggleExpand}
                onSelectFolder={onSelectFolder}
              />
            )}
          </div>
        );
      })}
    </>
  );
};

export const FolderTree: React.FC<Props> = ({
  nodes,
  activeFolder,
  expanded,
  onToggleExpand,
  onSelectFolder,
}) => {
  if (!nodes.length) return null;
  return (
    <div className="folder-tree" role="tree" aria-label="Folder hierarchy">
      {activeFolder && (
        <div className="folder-tree-row" style={{ paddingLeft: 4 }}>
          <span className="folder-tree-spacer" aria-hidden="true" />
          <button
            type="button"
            className="folder-tree-btn"
            onClick={() => onSelectFolder(null)}
          >
            <Folder size={13} className="folder-tree-icon" />
            <span className="folder-tree-label">All Folders</span>
          </button>
        </div>
      )}
      <TreeBranch
        nodes={nodes}
        depth={0}
        activeFolder={activeFolder}
        expanded={expanded}
        onToggleExpand={onToggleExpand}
        onSelectFolder={onSelectFolder}
      />
    </div>
  );
};
