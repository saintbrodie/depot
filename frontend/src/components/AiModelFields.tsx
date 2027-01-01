import React from 'react';

const AI_MODEL_FIELDS = [
  {
    operation: 'text_embed',
    label: 'Text Embedding Model',
    description: 'Search catalog text by meaning, even when the words differ.',
    placeholder: 'e.g. nomic-embed-text',
  },
  {
    operation: 'image_embed',
    label: 'Image Embedding Model',
    description: 'Find visually similar assets with Search by Image in the Library.',
    placeholder: 'Enter an image embedding model',
  },
  {
    operation: 'vision',
    label: 'Vision Model',
    description: 'Suggest descriptions and tags from asset previews.',
    placeholder: 'e.g. llama3.2-vision',
  },
] as const;

type AiModelOperation = typeof AI_MODEL_FIELDS[number]['operation'];
export type AiModelAssignments = Partial<Record<AiModelOperation, string>>;

export function isAiModelOperation(operation: string): operation is AiModelOperation {
  return AI_MODEL_FIELDS.some((field) => field.operation === operation);
}

export function getConfiguredAiModels(assignments: AiModelAssignments): Record<string, string> {
  const models: Record<string, string> = {};
  for (const { operation } of AI_MODEL_FIELDS) {
    const model = assignments[operation]?.trim();
    if (model) models[operation] = model;
  }
  return models;
}

export function formatAiOperation(operation: string): string {
  return AI_MODEL_FIELDS.find((field) => field.operation === operation)?.label ?? operation;
}

interface AiModelFieldsProps {
  idPrefix: string;
  assignments: AiModelAssignments;
  discoveredModels: string[];
  onChange: (assignments: AiModelAssignments) => void;
}

export const AiModelFields: React.FC<AiModelFieldsProps> = ({ idPrefix, assignments, discoveredModels, onChange }) => {
  const requirementId = `${idPrefix}-model-requirement`;
  const listId = `${idPrefix}-models-list`;

  return (
    <div role="group" aria-label="AI models" style={{ display: 'grid', gap: 10 }}>
      <div id={requirementId} style={{ fontSize: 12.5, color: 'var(--text-secondary)' }}>
        Choose or enter a compatible model for each feature you want. At least one model is required.
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))', gap: 12 }}>
        {AI_MODEL_FIELDS.map(({ operation, label, description, placeholder }) => {
          const inputId = `${idPrefix}-${operation}`;
          const descriptionId = `${inputId}-description`;
          return (
            <div key={operation} className="field">
              <label htmlFor={inputId}>{label}</label>
              <input
                id={inputId}
                list={discoveredModels.length ? listId : undefined}
                aria-describedby={`${descriptionId} ${requirementId}`}
                className="input mono"
                placeholder={discoveredModels.length ? 'Type or choose a model' : placeholder}
                value={assignments[operation] ?? ''}
                onChange={(e) => onChange({ ...assignments, [operation]: e.target.value })}
              />
              <small id={descriptionId} style={{ fontSize: 12, color: 'var(--text-secondary)' }}>{description}</small>
            </div>
          );
        })}
      </div>
      {discoveredModels.length > 0 && (
        <datalist id={listId}>
          {discoveredModels.map((model) => <option key={model} value={model} />)}
        </datalist>
      )}
    </div>
  );
};
