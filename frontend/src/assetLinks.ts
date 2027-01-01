import { AssetSummary } from './types';

export function assetPagePath(asset: Pick<AssetSummary, 'id' | 'url_slug' | 'virtual_item' | 'item_id'>): string {
  if (asset.virtual_item) return `/items/${encodeURIComponent(asset.item_id || asset.id)}`;
  return `/assets/${encodeURIComponent(asset.url_slug || asset.id)}`;
}
