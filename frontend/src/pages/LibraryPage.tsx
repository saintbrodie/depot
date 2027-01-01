import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  CornerLeftUp,
  Filter,
  FileArchive,
  Folder,
  FolderPlus,
  FolderTree as FolderTreeIcon,
  Heart,
  ImageIcon,
  Layers,
  LayoutGrid,
  List,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Tag as TagIcon,
  X,
} from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';
import { api, formatBytes, formatDate, formatFormatLabel, STREAMABLE_AUDIO_FORMATS } from '../api';
import { assetPagePath } from '../assetLinks';
import { claimPlayback } from '../mediaPlayback';
import { useAuth } from '../AuthContext';
import { AssetCard } from '../components/AssetCard';
import { FolderCard } from '../components/FolderCard';
import { FolderTree } from '../components/FolderTree';
import { ImageSearchDialog } from '../components/ImageSearchDialog';
import { Modal } from '../components/Modal';
import {
  AssetSummary,
  BulkPreviewResponse,
  CollectionSummary,
  Facets,
  FolderBrowserResponse,
  FolderTreeNode,
} from '../types';

interface Props {
  searchQuery: string;
}

interface ArchiveMemberResult {
  id: string;
  member_key: string;
  container_asset_id: string;
  container_title: string;
  size_bytes: number | null;
}

type Shelf = 'all' | 'recent' | 'viewed' | 'downloaded' | 'favorites';
type FilterSectionKey =
  | 'libraries'
  | 'categories'
  | 'ue_versions'
  | 'formats'
  | 'kinds'
  | 'applications'
  | 'folders'
  | 'collections'
  | 'publisher'
  | 'status'
  | 'tags';

const LIBRARY_PREFS_KEY = 'depot:library-prefs:v1';
const VALID_SHELVES: Shelf[] = ['all', 'recent', 'viewed', 'downloaded', 'favorites'];
const VALID_PAGE_SIZES = [24, 36, 72];
const VALID_THUMB_SIZES = ['sm', 'md', 'lg'] as const;

interface LibraryPrefs {
  thumbSize?: 'sm' | 'md' | 'lg';
  backdrop?: 'dark' | 'mid' | 'checker';
  view?: 'grid' | 'list';
  browse?: 'folders' | 'all';
  browseByLibrary?: Record<string, 'folders' | 'all'>;
  sort?: string;
  pageSize?: number;
  sidebarOpen?: boolean;
  shelf?: Shelf;
  library_id?: string;
  library_set_id?: string;
  category?: string;
  ue_version?: string;
  package_format?: string;
  kind?: string;
  application?: string;
  folder?: string;
  publisher?: string;
  tags?: string;
  collection_id?: string;
  availability?: string;
  has_preview?: string;
}

function loadLibraryPrefs(): LibraryPrefs {
  if (typeof window === 'undefined') return {};
  try {
    const raw = window.localStorage.getItem(LIBRARY_PREFS_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return {};
    return parsed as LibraryPrefs;
  } catch {
    return {};
  }
}

function saveLibraryPrefs(prefs: LibraryPrefs): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(LIBRARY_PREFS_KEY, JSON.stringify(prefs));
  } catch {
    // Ignore quota / privacy mode storage errors
  }
}

export const LibraryPage: React.FC<Props> = ({ searchQuery }) => {
  const { user, isGuest, notify } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const initialPrefsRef = useRef<LibraryPrefs | null>(null);
  if (initialPrefsRef.current === null) {
    initialPrefsRef.current = loadLibraryPrefs();
  }
  const initialPrefs = initialPrefsRef.current;
  const restoredRef = useRef(false);
  const pendingRestoreParams = useMemo(() => {
    if (searchParams.toString() !== '') return null;
    const saved = initialPrefs;
    const next = new URLSearchParams();
    if (saved.shelf && saved.shelf !== 'all' && VALID_SHELVES.includes(saved.shelf)) {
      if (!(isGuest && saved.shelf === 'favorites')) {
        next.set('shelf', saved.shelf);
      }
    }
    if (saved.library_set_id) next.set('library_set_id', saved.library_set_id);
    if (saved.library_id) next.set('library_id', saved.library_id);
    if (saved.category) next.set('category', saved.category);
    if (saved.ue_version) next.set('ue_version', saved.ue_version);
    if (saved.package_format) next.set('package_format', saved.package_format);
    if (saved.kind) next.set('kind', saved.kind);
    if (saved.application) next.set('application', saved.application);
    if (saved.folder) next.set('folder', saved.folder);
    if (saved.publisher) next.set('publisher', saved.publisher);
    if (saved.tags) next.set('tags', saved.tags);
    if (saved.collection_id) next.set('collection_id', saved.collection_id);
    if (saved.availability) next.set('availability', saved.availability);
    if (saved.has_preview) next.set('has_preview', saved.has_preview);
    if (saved.sort && saved.sort !== 'recent') next.set('sort', saved.sort);
    if (saved.view === 'list') next.set('view', 'list');
    const savedBrowse = saved.browseByLibrary?.[saved.library_id || '*'] ?? saved.browse;
    if (savedBrowse) next.set('browse', savedBrowse);
    if (saved.pageSize && saved.pageSize !== 36 && VALID_PAGE_SIZES.includes(saved.pageSize)) {
      next.set('page_size', String(saved.pageSize));
    }
    return next.toString() !== '' ? next : null;
    // Only compute once on mount
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const [items, setItems] = useState<AssetSummary[]>([]);
  const [librarySets, setLibrarySets] = useState<{ id: string; name: string }[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    api<{ items: { id: string; name: string }[] }>('/api/library-sets', { signal: controller.signal })
      .then(result => setLibrarySets(result.items))
      .catch(() => { if (!controller.signal.aborted) setLibrarySets([]); });
    return () => controller.abort();
  }, [user?.id]);
  const [facets, setFacets] = useState<Facets | null>(null);
  const facetsLoadedRef = useRef(false);
  const facetsLibraryIdRef = useRef<string | null>(null);
  const [folderData, setFolderData] = useState<FolderBrowserResponse | null>(null);
  const [folderLoading, setFolderLoading] = useState(false);
  const [folderTree, setFolderTree] = useState<FolderTreeNode[]>([]);
  const folderTreeLibRef = useRef<string | null>(null);
  const [folderRefreshNonce, setFolderRefreshNonce] = useState(0);
  const [expandedFolders, setExpandedFolders] = useState<Set<string>>(() => new Set());
  const lastSelectedIdRef = useRef<string | null>(null);
  const photoSelectionGroups = useRef(new Map<string, string>());
  const [total, setTotal] = useState(0);
  const [totalPages, setTotalPages] = useState(0);
  const [archiveMembers, setArchiveMembers] = useState<ArchiveMemberResult[]>([]);
  const [archiveTotal, setArchiveTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [imageSearchOpen, setImageSearchOpen] = useState(false);
  const imageSearchTrigger = useRef<HTMLButtonElement>(null);

  const [sidebarOpen, setSidebarOpen] = useState(() => {
    if (typeof window === 'undefined') return true;
    if (window.innerWidth <= 980) return false;
    return typeof initialPrefs.sidebarOpen === 'boolean' ? initialPrefs.sidebarOpen : true;
  });

  useEffect(() => {
    if (typeof window === 'undefined') return;
    let wasWide = window.innerWidth > 980;
    const onResize = () => {
      const isWide = window.innerWidth > 980;
      if (wasWide && !isWide) {
        setSidebarOpen(false);
      }
      wasWide = isWide;
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);
  const [thumbSize, setThumbSize] = useState<'sm' | 'md' | 'lg'>(() =>
    initialPrefs.thumbSize && (VALID_THUMB_SIZES as readonly string[]).includes(initialPrefs.thumbSize)
      ? initialPrefs.thumbSize
      : 'md'
  );
  const [cardBackdrop, setCardBackdrop] = useState<'dark' | 'mid' | 'checker'>(() =>
    initialPrefs.backdrop === 'mid' || initialPrefs.backdrop === 'checker' ? initialPrefs.backdrop : 'dark'
  );
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [playingAudioId, setPlayingAudioId] = useState<string | null>(null);
  const [tagFilterInput, setTagFilterInput] = useState('');

  // URL-synced state (falling back to remembered browser prefs only before initial restore completes)
  const fallbackPrefs = restoredRef.current ? {} : initialPrefs;
  const shelfParam = searchParams.get('shelf') as Shelf | null;
  const shelf: Shelf =
    shelfParam && VALID_SHELVES.includes(shelfParam)
      ? shelfParam
      : 'all';
  const viewParam = searchParams.get('view');
  const viewMode: 'grid' | 'list' =
    viewParam === 'list' || viewParam === 'grid'
      ? viewParam
      : fallbackPrefs.view === 'list'
        ? 'list'
        : 'grid';
  const browseParam = searchParams.get('browse');
  const browseMode: 'folders' | 'all' =
    browseParam === 'all' || browseParam === 'folders'
      ? browseParam
      : loadLibraryPrefs().browseByLibrary?.[searchParams.get('library_id') || '*'] ?? 'all';
  const sort = searchParams.get('sort') || fallbackPrefs.sort || 'recent';
  const page = Math.max(1, Number(searchParams.get('page') || 1) || 1);
  const pageSizeUrl = searchParams.get('page_size');
  const pageSizeRaw = pageSizeUrl
    ? Number(pageSizeUrl)
    : fallbackPrefs.pageSize ?? 36;
  const pageSize = VALID_PAGE_SIZES.includes(pageSizeRaw) ? pageSizeRaw : 36;

  const libraryId = searchParams.get('library_id') || '';
  const setId = searchParams.get('library_set_id') || '';
  const scopeKey = setId + '/' + libraryId;
  const category = searchParams.get('category') || '';
  const ueVersion = searchParams.get('ue_version') || '';
  const pkgFormat = searchParams.get('package_format') || '';
  const assetKind = searchParams.get('kind') || '';
  const application = searchParams.get('application') || '';
  const folder = searchParams.get('folder') || '';
  const publisher = searchParams.get('publisher') || '';
  const tagSlug = searchParams.get('tags') || '';
  const collectionId = searchParams.get('collection_id') || '';
  const availability = searchParams.get('availability') || '';
  const hasPreview = searchParams.get('has_preview') || '';
  const searchModeParam = searchParams.get('mode') || 'keyword';
  const searchMode: 'keyword' | 'hybrid' | 'semantic' =
    searchModeParam === 'hybrid' || searchModeParam === 'semantic' ? searchModeParam : 'keyword';
  const resultModeParam = searchParams.get('result_mode') || 'combined';
  const resultMode: 'combined' | 'packs' | 'files' =
    resultModeParam === 'packs' || resultModeParam === 'files' ? resultModeParam : 'combined';
  const [actualMode, setActualMode] = useState<string>('keyword');
  const [fallbackReason, setFallbackReason] = useState<string | null>(null);
  const searchAbortRef = useRef<AbortController | null>(null);
  const searchReqIdRef = useRef(0);

  const hasNonFolderFilters = Boolean(
    searchQuery.trim() ||
    category ||
    ueVersion ||
    pkgFormat ||
    assetKind ||
    application ||
    publisher ||
    tagSlug ||
    collectionId ||
    availability ||
    hasPreview
  );
  const effectiveBrowseMode: 'folders' | 'all' =
    shelf === 'all' && browseMode === 'folders' && !hasNonFolderFilters ? 'folders' : 'all';

  const [openSections, setOpenSections] = useState<Record<FilterSectionKey, boolean>>(() => ({
    libraries: true,
    categories: true,
    ue_versions: true,
    formats: Boolean(searchParams.get('package_format')),
    kinds: Boolean(searchParams.get('kind')),
    applications: Boolean(searchParams.get('application')),
    folders: true,
    collections: Boolean(searchParams.get('collection_id')),
    publisher: Boolean(searchParams.get('publisher')),
    status: Boolean(searchParams.get('availability') || searchParams.get('has_preview')),
    tags: Boolean(searchParams.get('tags')),
  }));

  // Restore saved filters, shelf, sort, view, and page size when opening bare '/'
  useEffect(() => {
    if (restoredRef.current) return;
    restoredRef.current = true;
    if (pendingRestoreParams) {
      setOpenSections((prev) => ({
        ...prev,
        formats: prev.formats || pendingRestoreParams.has('package_format'),
        kinds: prev.kinds || pendingRestoreParams.has('kind'),
        applications: prev.applications || pendingRestoreParams.has('application'),
        folders: prev.folders || pendingRestoreParams.has('folder'),
        collections: prev.collections || pendingRestoreParams.has('collection_id'),
        publisher: prev.publisher || pendingRestoreParams.has('publisher'),
        status: prev.status || pendingRestoreParams.has('availability') || pendingRestoreParams.has('has_preview'),
        tags: prev.tags || pendingRestoreParams.has('tags'),
      }));
      setSearchParams(pendingRestoreParams, { replace: true });
    }
  }, [pendingRestoreParams, setSearchParams]);

  // Persist current display, sorting, and filter preferences to localStorage
  useEffect(() => {
    if (!restoredRef.current) return;
    const isDesktop = typeof window === 'undefined' || window.innerWidth > 980;
    const prev = loadLibraryPrefs();
    const payload: LibraryPrefs = {
      thumbSize,
      backdrop: cardBackdrop !== 'dark' ? cardBackdrop : undefined,
      view: viewMode,
      browse: browseMode,
      browseByLibrary: { ...prev.browseByLibrary, [libraryId || '*']: browseMode },
      sort,
      pageSize,
      sidebarOpen: isDesktop ? sidebarOpen : prev.sidebarOpen,
      shelf: shelf !== 'all' ? shelf : undefined,
      library_id: libraryId || undefined,
      library_set_id: setId || undefined,
      category: category || undefined,
      ue_version: ueVersion || undefined,
      package_format: pkgFormat || undefined,
      kind: assetKind || undefined,
      application: application || undefined,
      folder: folder || undefined,
      publisher: publisher || undefined,
      tags: tagSlug || undefined,
      collection_id: collectionId || undefined,
      availability: availability || undefined,
      has_preview: hasPreview || undefined,
    };
    saveLibraryPrefs(payload);
    initialPrefsRef.current = payload;
  }, [
    thumbSize,
    cardBackdrop,
    viewMode,
    browseMode,
    sort,
    pageSize,
    sidebarOpen,
    shelf,
    libraryId,
    setId,
    category,
    ueVersion,
    pkgFormat,
    assetKind,
    application,
    folder,
    publisher,
    tagSlug,
    collectionId,
    availability,
    hasPreview,
  ]);

  const updateParams = useCallback(
    (patch: Record<string, string | null>, resetPage = true) => {
      const next = new URLSearchParams(searchParams);
      for (const [k, v] of Object.entries(patch)) {
        if (v === null || v === '') next.delete(k);
        else next.set(k, v);
      }
      if ('library_id' in patch && !('browse' in patch)) next.delete('browse');
      if (resetPage) next.delete('page');
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams]
  );

  // Selection & bulk actions
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [collections, setCollections] = useState<CollectionSummary[]>([]);
  const [bulkTagInput, setBulkTagInput] = useState('');
  const [bulkCollectionId, setBulkCollectionId] = useState('');
  const [bulkPublisherInput, setBulkPublisherInput] = useState('');
  const [bulkCategorySlug, setBulkCategorySlug] = useState('');
  const [bulkPreview, setBulkPreview] = useState<{ action: string; extra: Record<string, any>; data: BulkPreviewResponse } | null>(null);
  const [lastBatchId, setLastBatchId] = useState<string | null>(null);
  const [smartModalOpen, setSmartModalOpen] = useState(false);
  const [smartName, setSmartName] = useState('');
  const [smartScope, setSmartScope] = useState<'team' | 'project' | 'personal'>('team');

  useEffect(() => {
    api<{ items: CollectionSummary[] }>('/api/collections')
      .then((res) => setCollections(res.items))
      .catch(() => {});
  }, []);

  // Auto-expand ancestor segments in the Explorer sidebar tree when folder changes
  useEffect(() => {
    if (!folder) return;
    const parts = folder.split('/').filter(Boolean);
    if (!parts.length) return;
    setExpandedFolders((prev) => {
      const next = new Set(prev);
      let acc = '';
      for (const seg of parts) {
        acc = acc ? `${acc}/${seg}` : seg;
        next.add(acc);
      }
      return next;
    });
  }, [folder]);

  // Load collapsible Explorer folder tree & current subfolder context cards
  useEffect(() => {
    if (!restoredRef.current && pendingRestoreParams) return;
    if (shelf !== 'all' || effectiveBrowseMode !== 'folders') return;
    let cancelled = false;
    setFolderLoading(true);
    const needTree = folderTreeLibRef.current !== scopeKey;
    const params = new URLSearchParams();
    if (setId) params.set('library_set_id', setId);
    if (libraryId) params.set('library_id', libraryId);
    if (folder) params.set('folder', folder);
    params.set('include_tree', needTree ? 'true' : 'false');

    api<FolderBrowserResponse>(`/api/assets/folders?${params.toString()}`)
      .then((res) => {
        if (cancelled) return;
        setFolderData(res);
        if (needTree) {
          setFolderTree(res.tree || []);
          folderTreeLibRef.current = scopeKey;
        }
      })
      .catch(() => {
        if (!cancelled) setFolderData(null);
      })
      .finally(() => {
        if (!cancelled) setFolderLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [scopeKey, libraryId, setId, folder, shelf, effectiveBrowseMode, folderRefreshNonce, pendingRestoreParams]);

  const loadAssets = useCallback(async () => {
    if (!restoredRef.current && pendingRestoreParams) return;
    if (searchAbortRef.current) searchAbortRef.current.abort();
    const controller = new AbortController();
    searchAbortRef.current = controller;
    const reqId = ++searchReqIdRef.current;
    setLoading(true);
    try {
      if (shelf === 'viewed' || shelf === 'downloaded' || shelf === 'recent') {
        const scopeParams = new URLSearchParams();
        if (setId) scopeParams.set('library_set_id', setId);
        if (libraryId) scopeParams.set('library_id', libraryId);
        const shelves = await api<{
          recently_added: AssetSummary[];
          recently_viewed: AssetSummary[];
          frequently_downloaded: AssetSummary[];
        }>('/api/assets/shelves?' + scopeParams, { signal: controller.signal });
        if (reqId !== searchReqIdRef.current) return;
        const map = {
          recent: shelves.recently_added,
          viewed: shelves.recently_viewed,
          downloaded: shelves.frequently_downloaded,
        };
        setItems(map[shelf]);
        setArchiveMembers([]);
        setArchiveTotal(0);
        setTotal(map[shelf].length);
        setTotalPages(1);
        if (!facetsLoadedRef.current || facetsLibraryIdRef.current !== scopeKey) {
          const fRes = await api<{ facets: Facets }>('/api/assets?page_size=1&' + scopeParams, { signal: controller.signal });
          if (reqId !== searchReqIdRef.current) return;
          setFacets(fRes.facets);
          facetsLoadedRef.current = true;
          facetsLibraryIdRef.current = scopeKey;
        }
        setLoading(false);
        return;
      }

      const needFacets = !facetsLoadedRef.current || facetsLibraryIdRef.current !== scopeKey;
      const params = new URLSearchParams();
      params.set('group_photos', 'true');
      if (!needFacets) params.set('include_facets', 'false');
      else params.set('facet_scope', 'catalog');
      if (searchQuery.trim()) params.set('q', searchQuery.trim());
      if (setId) params.set('library_set_id', setId);
      if (libraryId) params.set('library_id', libraryId);
      if (category) params.set('category', category);
      if (ueVersion) params.set('ue_version', ueVersion);
      if (pkgFormat) params.set('package_format', pkgFormat);
      if (assetKind) params.set('kind', assetKind);
      if (application) params.set('application', application);
      if (folder) params.set('folder', folder);
      if (effectiveBrowseMode === 'folders') params.set('folder_recursive', 'false');
      if (publisher) params.set('publisher', publisher);
      if (tagSlug) params.set('tags', tagSlug);
      if (collectionId) params.set('collection_id', collectionId);
      if (availability) params.set('availability', availability);
      if (hasPreview === 'true' || hasPreview === 'false') params.set('has_preview', hasPreview);
      if (searchMode !== 'keyword') params.set('mode', searchMode);
      if (resultMode !== 'combined') params.set('result_mode', resultMode);
      if (shelf === 'favorites') params.set('favorites_only', 'true');
      params.set('sort', sort);
      params.set('page', String(page));
      params.set('page_size', String(pageSize));

      const res = await api<{
        items: AssetSummary[];
        total: number;
        total_pages: number;
        facets: Facets;
        search_mode_actual?: string;
        fallback_reason?: string | null;
        intent_reason?: string | null;
        components?: ArchiveMemberResult[];
        component_total?: number;
        component_total_pages?: number;
      }>(`/api/assets?${params.toString()}`, { signal: controller.signal });
      if (reqId !== searchReqIdRef.current) return;

      for (const asset of res.items) {
        if (asset.photo_group) photoSelectionGroups.current.set(asset.id, asset.photo_group.id);
        else photoSelectionGroups.current.delete(asset.id);
      }
      setItems(res.items);
      setArchiveMembers(res.components || []);
      setArchiveTotal(res.component_total || 0);
      setTotal(res.total);
      setTotalPages(Math.max(res.total_pages, res.component_total_pages || 0));
      if (needFacets) {
        setFacets(res.facets);
        facetsLoadedRef.current = true;
        facetsLibraryIdRef.current = scopeKey;
      }
      setActualMode(res.search_mode_actual || 'keyword');
      setFallbackReason(res.fallback_reason || null);
    } catch (err: any) {
      if (err?.name === 'AbortError' || reqId !== searchReqIdRef.current) return;
      setItems([]); setFacets(null); setTotal(0); setArchiveMembers([]); setArchiveTotal(0);
      facetsLoadedRef.current = false;
      notify(err.message || 'Failed loading assets', 'error');
    } finally {
      if (reqId === searchReqIdRef.current) setLoading(false);
    }
  }, [
    searchQuery,
    libraryId,
    setId,
    category,
    ueVersion,
    pkgFormat,
    assetKind,
    application,
    folder,
    publisher,
    tagSlug,
    collectionId,
    availability,
    hasPreview,
    searchMode,
    resultMode,
    shelf,
    effectiveBrowseMode,
    sort,
    page,
    pageSize,
    notify,
  ]);

  useEffect(() => {
    const t = setTimeout(loadAssets, searchQuery ? 200 : 0);
    return () => clearTimeout(t);
  }, [loadAssets, searchQuery]);

  // Refresh results, facets, and folder counts automatically when scans/jobs commit or finish
  useEffect(() => {
    const onCatalogUpdated = () => {
      facetsLoadedRef.current = false;
      folderTreeLibRef.current = null;
      setFolderRefreshNonce((n) => n + 1);
      loadAssets();
    };
    window.addEventListener('depot:catalog-updated', onCatalogUpdated);
    return () => window.removeEventListener('depot:catalog-updated', onCatalogUpdated);
  }, [loadAssets]);

  const selectableItems = items.filter((asset) => !asset.virtual_item);
  const toggleSelect = (id: string, shiftKey = false) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (shiftKey && lastSelectedIdRef.current) {
        const ids = selectableItems.map((a) => a.id);
        const start = ids.indexOf(lastSelectedIdRef.current);
        const end = ids.indexOf(id);
        if (start !== -1 && end !== -1) {
          const [lo, hi] = start < end ? [start, end] : [end, start];
          for (let i = lo; i <= hi; i++) next.add(ids[i]);
          lastSelectedIdRef.current = id;
          return next;
        }
      }
      if (next.has(id)) next.delete(id);
      else next.add(id);
      lastSelectedIdRef.current = id;
      return next;
    });
  };

  useEffect(() => {
    return () => {
      if (audioRef.current) {
        audioRef.current.pause();
        audioRef.current = null;
      }
    };
  }, []);

  const toggleInlineAudio = useCallback(
    (asset: AssetSummary) => {
      if (playingAudioId === asset.id) {
        audioRef.current?.pause();
        setPlayingAudioId(null);
        return;
      }
      if (audioRef.current) {
        audioRef.current.pause();
      }
      if (!asset.audio_preview_url) return;
      const el = new Audio(asset.audio_preview_url);
      audioRef.current = el;
      el.onplay = () => claimPlayback(el);
      el.onpause = () => setPlayingAudioId(cur => cur === asset.id ? null : cur);
      setPlayingAudioId(asset.id);
      el.onended = () => setPlayingAudioId((cur) => (cur === asset.id ? null : cur));
      el.onerror = () => {
        setPlayingAudioId((cur) => (cur === asset.id ? null : cur));
        notify('Could not play audio preview', 'error');
      };
      el.play().catch(() => {
        setPlayingAudioId((cur) => (cur === asset.id ? null : cur));
      });
    },
    [playingAudioId, notify]
  );

  const toggleFavorite = async (id: string) => {
    try {
      const asset = items.find((entry) => entry.id === id);
      const group = asset?.photo_group;
      const endpoint = group ? `/api/photos/${group.id}/favorite`
        : asset?.virtual_item ? `/api/items/${id}/favorite` : `/api/favorites/${id}`;
      const res = await api<{ is_favorite: boolean }>(endpoint, { method: 'POST' });
      setItems((prev) => prev.map((asset) => {
        if (asset.id !== id) return asset;
        return asset.photo_group
          ? { ...asset, photo_group: { ...asset.photo_group, is_favorite: res.is_favorite } }
          : { ...asset, is_favorite: res.is_favorite };
      }));
      notify(res.is_favorite ? 'Added to favorites' : 'Removed from favorites', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed to update favorite', 'error');
    }
  };

  const copyPath = async (p: string) => {
    try {
      await navigator.clipboard.writeText(p);
      notify('Copied network path to clipboard', 'success');
    } catch {
      notify('Could not copy path to clipboard', 'error');
    }
  };

  const clearFilters = () => {
    const next = new URLSearchParams();
    if (searchQuery.trim()) next.set('q', searchQuery.trim());
    if (viewMode !== 'grid') next.set('view', viewMode);
    if (browseMode === 'folders') next.set('browse', 'folders');
    if (sort !== 'recent') next.set('sort', sort);
    if (pageSize !== 36) next.set('page_size', String(pageSize));
    const isDesktop = typeof window === 'undefined' || window.innerWidth > 980;
    const prev = loadLibraryPrefs();
    const cleared: LibraryPrefs = {
      thumbSize,
      view: viewMode,
      browse: browseMode,
      browseByLibrary: { ...prev.browseByLibrary, [libraryId || '*']: browseMode },
      sort,
      pageSize,
      sidebarOpen: isDesktop ? sidebarOpen : prev.sidebarOpen,
    };
    saveLibraryPrefs(cleared);
    initialPrefsRef.current = cleared;
    setSearchParams(next, { replace: true });
    setTagFilterInput('');
  };

  const activeFilterCount = [
    libraryId,
    setId,
    category,
    ueVersion,
    pkgFormat,
    assetKind,
    application,
    folder,
    publisher,
    tagSlug,
    collectionId,
    availability,
    hasPreview,
  ].filter(Boolean).length;

  const filteredFacetTags = useMemo(() => {
    if (!facets?.tags) return [];
    const q = tagFilterInput.trim().toLowerCase();
    const list = q ? facets.tags.filter((t) => t.name.toLowerCase().includes(q)) : facets.tags;
    return list.slice(0, 60);
  }, [facets?.tags, tagFilterInput]);

  const toggleExpandFolder = useCallback((path: string) => {
    setExpandedFolders((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }, []);

  const navigateFolder = useCallback(
    (nextPath: string | null) => {
      updateParams({ shelf: null, folder: nextPath });
    },
    [updateParams]
  );

  const switchToFolderBrowse = useCallback(() => {
    updateParams({
      shelf: null,
      browse: 'folders',
      category: null,
      ue_version: null,
      package_format: null,
      kind: null,
      application: null,
      publisher: null,
      tags: null,
      collection_id: null,
      availability: null,
      has_preview: null,
    });
  }, [updateParams]);

  const toggleSection = (k: FilterSectionKey) => {
    setOpenSections((prev) => ({ ...prev, [k]: !prev[k] }));
  };

  const buildBulkPayload = (action: string, extra: Record<string, any> = {}) => {
    const ids = Array.from(selected);
    const sharedAction = ['add_tags', 'remove_tags', 'add_to_collection'].includes(action);
    const groups = photoSelectionGroups.current;
    const assetIds = ids.filter((id) => !sharedAction || !groups.has(id));
    const photoGroupIds = Array.from(new Set(sharedAction ? ids.flatMap((id) => groups.get(id) ?? []) : []));
    return { ids, payload: { asset_ids: assetIds, photo_group_ids: photoGroupIds, action, ...extra } };
  };

  const previewBulk = async (action: string, extra: Record<string, any> = {}) => {
    const { ids, payload } = buildBulkPayload(action, extra);
    if (!ids.length) return;
    try {
      const data = await api<BulkPreviewResponse>('/api/assets/bulk/preview', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      setBulkPreview({ action, extra, data });
    } catch (err: any) {
      notify(err.message || 'Bulk preview failed', 'error');
    }
  };

  const runBulk = async (action: string, extra: Record<string, any> = {}) => {
    const { ids, payload } = buildBulkPayload(action, extra);
    if (!ids.length) return;
    try {
      const res = await api<{ batch_id?: string | null; reversible?: boolean }>('/api/assets/bulk', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      setBulkPreview(null);
      if (res.reversible && res.batch_id) setLastBatchId(res.batch_id);
      notify(`Applied bulk action to ${ids.length} asset(s)`, 'success');
      setSelected(new Set());
      setBulkTagInput('');
      setBulkCollectionId('');
      setBulkPublisherInput('');
      setBulkCategorySlug('');
      facetsLoadedRef.current = false;
      folderTreeLibRef.current = null;
      setFolderRefreshNonce((n) => n + 1);
      loadAssets();
    } catch (err: any) {
      notify(err.message || 'Bulk action failed', 'error');
    }
  };

  const undoLastBulk = async () => {
    if (!lastBatchId) return;
    try {
      await api(`/api/assets/bulk/${lastBatchId}/undo`, { method: 'POST' });
      setLastBatchId(null);
      notify('Reverted last bulk edit', 'success');
      facetsLoadedRef.current = false;
      folderTreeLibRef.current = null;
      setFolderRefreshNonce((n) => n + 1);
      loadAssets();
    } catch (err: any) {
      notify(err.message || 'Undo failed', 'error');
    }
  };

  const saveSmartCollection = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!smartName.trim()) return;
    try {
      await api('/api/smart-collections', {
        method: 'POST',
        body: JSON.stringify({
          name: smartName.trim(),
          scope: smartScope,
          definition: {
            query_version: '1',
            q: searchQuery.trim() || null,
            library_id: libraryId || null,
            library_set_id: setId || null,
            category: category || null,
            kind: assetKind || null,
            application: application || null,
            package_format: pkgFormat || null,
            folder: folder || null,
            tags: tagSlug ? tagSlug.split(',').map((s) => s.trim()).filter(Boolean) : [],
            availability: availability || null,
            has_preview: hasPreview === 'true' ? true : hasPreview === 'false' ? false : null,
            mode: searchMode,
            result_mode: resultMode,
            sort,
          },
        }),
      });
      setSmartModalOpen(false);
      setSmartName('');
      notify('Saved dynamic smart collection', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed saving smart collection', 'error');
    }
  };

  const triggerScanForSelectedLibrary = async (targetLibId: string) => {
    try {
      const res = await api<{ already_running?: boolean }>(`/api/libraries/${targetLibId}/scan`, {
        method: 'POST',
        body: JSON.stringify({ force: false }),
      });
      const targetLib = facets?.libraries.find((l) => l.id === targetLibId);
      const isInitialScan = targetLib ? targetLib.count === 0 : total === 0;
      const libLabel = targetLib ? ` "${targetLib.name}"` : '';
      notify(
        res.already_running
          ? `A scan job is already running for${libLabel || ' this library'}`
          : `${isInitialScan ? 'Scan' : 'Rescan'} started for${libLabel || ' library'}`,
        res.already_running ? 'info' : 'success'
      );
      window.dispatchEvent(new Event('depot:jobs-changed'));
    } catch (err: any) {
      notify(err.message || 'Failed to start scan', 'error');
    }
  };

  return (
    <div className="library-layout">
      {sidebarOpen && (
        <aside className="filter-sidebar" aria-label="Asset filters">
          <div className="filter-sidebar-header"
            style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
            <h2 style={{ margin: 0, fontWeight: 600, fontSize: 13.5 }}>Filters</h2>
            <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
              {activeFilterCount > 0 && (
                <button type="button" className="btn btn-sm btn-ghost" onClick={clearFilters}>
                  Clear ({activeFilterCount})
                </button>
              )}
              {typeof window !== 'undefined' && window.innerWidth <= 980 && (
                <button
                  type="button"
                  className="btn btn-sm btn-ghost btn-icon"
                  onClick={() => setSidebarOpen(false)}
                  aria-label="Close filters"
                >
                  <X size={15} />
                </button>
              )}
            </div>
          </div>

          {(librarySets.length > 0 || setId) && <label className="filter-section">
            Library set
            <select aria-label="Library set" className="select" value={setId} onChange={event => updateParams({
              library_set_id: event.target.value || null, library_id: null, folder: null,
            })}>
              <option value="">All connections</option>
              {setId && !librarySets.some(set => set.id === setId) && <option value={setId}>Selected set</option>}
              {librarySets.map(set => <option key={set.id} value={set.id}>{set.name}</option>)}
            </select>
          </label>}
          {/* Libraries */}
          {facets && facets.libraries.length > 0 && (
            <div className="filter-section">
              <button
                type="button"
                className="filter-accordion-btn"
                aria-expanded={openSections.libraries}
                onClick={() => toggleSection('libraries')}
              >
                <span>Libraries</span>
                <ChevronDown
                  size={14}
                  style={{ transform: openSections.libraries ? 'rotate(0deg)' : 'rotate(-90deg)', transition: 'transform 0.15s' }}
                />
              </button>
              {openSections.libraries && (
                <div style={{ marginTop: 4 }}>
                  {facets.libraries.map((lib) => (
                    <button
                      key={lib.id}
                      type="button"
                      className={`filter-item ${libraryId === lib.id ? 'active' : ''}`}
                      onClick={() =>
                        updateParams({
                          shelf: null,
                          library_id: libraryId === lib.id ? null : lib.id,
                          folder: null,
                        })
                      }
                    >
                      <span style={{ display: 'flex', alignItems: 'center', gap: 7, overflow: 'hidden' }}>
                        <span
                          className="filter-dot"
                          style={{ background: lib.health_status === 'offline' ? '#f43f5e' : '#10b981' }}
                        />
                        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{lib.name}</span>
                      </span>
                      <span className="filter-count">{lib.count}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Folders (Collapsible Explorer Tree) */}
          {effectiveBrowseMode === 'folders' && folderTree.length > 0 && (
            <div className="filter-section">
              <button
                type="button"
                className="filter-accordion-btn"
                aria-expanded={openSections.folders}
                onClick={() => toggleSection('folders')}
              >
                <span>Folders{folder ? ` · ${folder.split('/').pop()}` : ''}</span>
                <ChevronDown
                  size={14}
                  style={{ transform: openSections.folders ? 'rotate(0deg)' : 'rotate(-90deg)', transition: 'transform 0.15s' }}
                />
              </button>
              {openSections.folders && (
                <FolderTree
                  nodes={folderTree}
                  activeFolder={folder}
                  expanded={expandedFolders}
                  onToggleExpand={toggleExpandFolder}
                  onSelectFolder={navigateFolder}
                />
              )}
            </div>
          )}

          {/* Categories */}
          {facets && (
            <div className="filter-section">
              <button
                type="button"
                className="filter-accordion-btn"
                aria-expanded={openSections.categories}
                onClick={() => toggleSection('categories')}
              >
                <span>Categories</span>
                <ChevronDown
                  size={14}
                  style={{ transform: openSections.categories ? 'rotate(0deg)' : 'rotate(-90deg)', transition: 'transform 0.15s' }}
                />
              </button>
              {openSections.categories && (
                <div style={{ marginTop: 4 }}>
                  {facets.categories
                    .filter((c) => c.count > 0 || category === c.slug)
                    .map((c) => (
                      <button
                        key={c.slug}
                        type="button"
                        className={`filter-item ${category === c.slug ? 'active' : ''}`}
                        onClick={() =>
                          updateParams({ shelf: null, category: category === c.slug ? null : c.slug })
                        }
                      >
                        <span style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                          <span className="filter-dot" style={{ background: c.color }} />
                          {c.name}
                        </span>
                        <span className="filter-count">{c.count}</span>
                      </button>
                    ))}
                </div>
              )}
            </div>
          )}

          {/* UE Versions */}
          {facets && facets.ue_versions.length > 0 && (
            <div className="filter-section">
              <button
                type="button"
                className="filter-accordion-btn"
                aria-expanded={openSections.ue_versions}
                onClick={() => toggleSection('ue_versions')}
              >
                <span>Unreal Version{ueVersion ? ` · ${ueVersion}` : ''}</span>
                <ChevronDown
                  size={14}
                  style={{ transform: openSections.ue_versions ? 'rotate(0deg)' : 'rotate(-90deg)', transition: 'transform 0.15s' }}
                />
              </button>
              {openSections.ue_versions && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
                  {facets.ue_versions.slice(0, 14).map((v) => (
                    <button
                      key={v.value}
                      type="button"
                      className={`badge ${ueVersion === v.value ? 'badge-accent' : 'badge-neutral'}`}
                      style={{ cursor: 'pointer', minHeight: 28, padding: '4px 9px' }}
                      onClick={() =>
                        updateParams({ shelf: null, ue_version: ueVersion === v.value ? null : v.value })
                      }
                    >
                      {v.value} <span style={{ opacity: 0.75 }}>{v.count}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Package Format */}
          {facets && facets.formats.length > 0 && (
            <div className="filter-section">
              <button
                type="button"
                className="filter-accordion-btn"
                aria-expanded={openSections.formats}
                onClick={() => toggleSection('formats')}
              >
                <span>Format{pkgFormat ? ` · ${formatFormatLabel(pkgFormat)}` : ''}</span>
                <ChevronDown
                  size={14}
                  style={{ transform: openSections.formats ? 'rotate(0deg)' : 'rotate(-90deg)', transition: 'transform 0.15s' }}
                />
              </button>
              {openSections.formats && (
                <div style={{ marginTop: 4 }}>
                  {facets.formats.map((f) => (
                    <button
                      key={f.value}
                      type="button"
                      className={`filter-item ${pkgFormat === f.value ? 'active' : ''}`}
                      onClick={() =>
                        updateParams({ shelf: null, package_format: pkgFormat === f.value ? null : f.value })
                      }
                    >
                      <span>{formatFormatLabel(f.value)}</span>
                      <span className="filter-count">{f.count}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {([
            { key: 'kinds', label: 'Asset kind', parameter: 'kind', value: assetKind, entries: facets?.kinds },
            { key: 'applications', label: 'Application', parameter: 'application', value: application, entries: facets?.applications },
          ] as const).map(filter => filter.entries?.length ? (
            <div className="filter-section" key={filter.key}>
              <button type="button" className="filter-accordion-btn" aria-expanded={openSections[filter.key]}
                onClick={() => toggleSection(filter.key)}>
                <span>{filter.label}{filter.value ? ` · ${filter.value.replace(/[_-]/g, ' ')}` : ''}</span>
                <ChevronDown size={14} style={{ transform: openSections[filter.key] ? 'rotate(0deg)' : 'rotate(-90deg)' }} />
              </button>
              {openSections[filter.key] && filter.entries.map(entry => (
                <button key={entry.value} type="button" aria-pressed={filter.value === entry.value}
                  className={`filter-item ${filter.value === entry.value ? 'active' : ''}`}
                  onClick={() => updateParams({ shelf: null, [filter.parameter]: filter.value === entry.value ? null : entry.value })}>
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {entry.value.replace(/[_-]/g, ' ')}
                  </span>
                  <span className="filter-count">{entry.count}</span>
                </button>
              ))}
            </div>
          ) : null)}

          {/* Collections */}
          {collections.length > 0 && (
            <div className="filter-section">
              <button
                type="button"
                className="filter-accordion-btn"
                aria-expanded={openSections.collections}
                onClick={() => toggleSection('collections')}
              >
                <span>Collections{collectionId ? ' · 1' : ''}</span>
                <ChevronDown
                  size={14}
                  style={{ transform: openSections.collections ? 'rotate(0deg)' : 'rotate(-90deg)', transition: 'transform 0.15s' }}
                />
              </button>
              {openSections.collections && (
                <div style={{ marginTop: 4 }}>
                  {collections.map((col) => (
                    <button
                      key={col.id}
                      type="button"
                      className={`filter-item ${collectionId === col.id ? 'active' : ''}`}
                      onClick={() =>
                        updateParams({ shelf: null, collection_id: collectionId === col.id ? null : col.id })
                      }
                    >
                      <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{col.name}</span>
                      <span className="filter-count">{col.asset_count || 0}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Publishers */}
          {facets && facets.publishers.length > 0 && (
            <div className="filter-section">
              <button
                type="button"
                className="filter-accordion-btn"
                aria-expanded={openSections.publisher}
                onClick={() => toggleSection('publisher')}
              >
                <span>Publisher{publisher ? ' · 1' : ''}</span>
                <ChevronDown
                  size={14}
                  style={{ transform: openSections.publisher ? 'rotate(0deg)' : 'rotate(-90deg)', transition: 'transform 0.15s' }}
                />
              </button>
              {openSections.publisher && (
                <select
                  className="select"
                  aria-label="Filter by publisher"
                  style={{ width: '100%', marginTop: 6 }}
                  value={publisher}
                  onChange={(e) => updateParams({ shelf: null, publisher: e.target.value || null })}
                >
                  <option value="">All publishers</option>
                  {facets.publishers.map((p) => (
                    <option key={p.value} value={p.value}>
                      {p.value} ({p.count})
                    </option>
                  ))}
                </select>
              )}
            </div>
          )}

          {/* Availability & Preview */}
          <div className="filter-section">
            <button
              type="button"
              className="filter-accordion-btn"
              aria-expanded={openSections.status}
              onClick={() => toggleSection('status')}
            >
              <span>Status{availability || hasPreview ? ' · active' : ''}</span>
              <ChevronDown
                size={14}
                style={{ transform: openSections.status ? 'rotate(0deg)' : 'rotate(-90deg)', transition: 'transform 0.15s' }}
              />
            </button>
            {openSections.status && (
              <div className="field" style={{ gap: 8, marginTop: 6 }}>
                <select
                  className="select"
                  aria-label="Filter by availability"
                  value={availability}
                  onChange={(e) => updateParams({ shelf: null, availability: e.target.value || null })}
                >
                  <option value="">Any availability</option>
                  <option value="available">Available</option>
                  <option value="offline">Offline</option>
                  <option value="missing">Missing</option>
                </select>
                <select
                  className="select"
                  aria-label="Filter by preview image status"
                  value={hasPreview}
                  onChange={(e) => updateParams({ shelf: null, has_preview: e.target.value || null })}
                >
                  <option value="">Any preview status</option>
                  <option value="true">Has preview image</option>
                  <option value="false">Missing preview</option>
                </select>
              </div>
            )}
          </div>

          {/* Tags */}
          {facets && facets.tags.length > 0 && (
            <div className="filter-section">
              <button
                type="button"
                className="filter-accordion-btn"
                aria-expanded={openSections.tags}
                onClick={() => toggleSection('tags')}
              >
                <span>Tags{tagSlug ? ` · #${tagSlug}` : ''}</span>
                <ChevronDown
                  size={14}
                  style={{ transform: openSections.tags ? 'rotate(0deg)' : 'rotate(-90deg)', transition: 'transform 0.15s' }}
                />
              </button>
              {openSections.tags && (
                <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <input
                    className="input"
                    style={{ height: 32, padding: '0 9px', fontSize: 12.5 }}
                    aria-label="Filter tag list"
                    placeholder="Filter tags…"
                    value={tagFilterInput}
                    onChange={(e) => setTagFilterInput(e.target.value)}
                  />
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
                    {filteredFacetTags.map((t) => (
                      <button
                        key={t.slug}
                        type="button"
                        className={`badge ${tagSlug === t.slug ? 'badge-cyan' : 'badge-neutral'}`}
                        style={{ cursor: 'pointer', minHeight: 26, padding: '3px 8px' }}
                        onClick={() =>
                          updateParams({ shelf: null, tags: tagSlug === t.slug ? null : t.slug })
                        }
                      >
                        #{t.name}
                      </button>
                    ))}
                    {filteredFacetTags.length === 0 && (
                      <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>No matching tags.</span>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}
        </aside>
      )}

      <main className="library-main">
        <h1 className="sr-only">Depot Asset Library</h1>

        <div className="shelf-tabs" role="tablist" aria-label="Asset shelves">
          {(
            [
              ['all', 'All Assets'],
              ...(!isGuest ? [['favorites', 'Favorites']] : []),
              ['recent', 'Recently Added'],
              ['viewed', 'Recently Viewed'],
              ['downloaded', 'Most Downloaded'],
            ] as [Shelf, string][]
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={shelf === key}
              className={`shelf-pill ${shelf === key ? 'active' : ''}`}
              onClick={() => updateParams({ shelf: key === 'all' ? null : key })}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="toolbar library-toolbar">
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn-sm"
              aria-expanded={sidebarOpen}
              onClick={() => setSidebarOpen((o) => !o)}
            >
              <Filter size={13} /> {sidebarOpen ? 'Hide Filters' : 'Filters'}
              {activeFilterCount > 0 ? ` (${activeFilterCount})` : ''}
            </button>
            <button
              ref={imageSearchTrigger}
              type="button"
              className="btn btn-sm"
              aria-haspopup="dialog"
              onClick={() => setImageSearchOpen(true)}
            >
              <ImageIcon size={14} /> Search by Image
            </button>
            {shelf === 'all' && !searchQuery.trim() && (
              <div
                style={{
                  display: 'flex',
                  border: '1px solid var(--border-default)',
                  borderRadius: 'var(--radius-sm)',
                  overflow: 'hidden',
                }}
              >
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  style={{
                    borderRadius: 0,
                    background: effectiveBrowseMode === 'folders' ? 'var(--bg-hover)' : undefined,
                    color: effectiveBrowseMode === 'folders' ? 'var(--text-primary)' : undefined,
                  }}
                  disabled={Boolean(searchQuery.trim())}
                  onClick={switchToFolderBrowse}
                  title={
                    searchQuery.trim()
                      ? 'Clear search to browse by folder'
                      : 'Browse by folder hierarchy (Explorer / Bridge view)'
                  }
                  aria-pressed={effectiveBrowseMode === 'folders'}
                >
                  <FolderTreeIcon size={13} /> Folders
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  style={{
                    borderRadius: 0,
                    background: effectiveBrowseMode === 'all' ? 'var(--bg-hover)' : undefined,
                    color: effectiveBrowseMode === 'all' ? 'var(--text-primary)' : undefined,
                  }}
                  onClick={() => updateParams({ browse: 'all' })}
                  title="Browse asset cards across subfolders"
                  aria-pressed={effectiveBrowseMode === 'all'}
                >
                  <Layers size={13} /> Gallery
                </button>
              </div>
            )}
            <div
              role="group"
              aria-label="Result mode"
              style={{
                display: 'flex',
                border: '1px solid var(--border-default)',
                borderRadius: 'var(--radius-sm)',
                overflow: 'hidden',
              }}
            >
              {(['combined', 'packs', 'files'] as const).map((rm) => (
                <button
                  key={rm}
                  type="button"
                  className="btn btn-sm btn-ghost"
                  style={{
                    borderRadius: 0,
                    background: resultMode === rm ? 'var(--bg-hover)' : undefined,
                    color: resultMode === rm ? 'var(--text-primary)' : undefined,
                  }}
                  aria-pressed={resultMode === rm}
                  onClick={() => updateParams({ result_mode: rm === 'combined' ? null : rm })}
                >
                  {rm === 'combined' ? 'Combined' : rm === 'packs' ? 'Packs' : 'Files'}
                </button>
              ))}
            </div>
            {searchQuery.trim() && (libraryId || folder) && (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => updateParams({ library_id: null, folder: null })}
                title="Remove library and folder scope to search across all authorized libraries"
              >
                Search everywhere
              </button>
            )}
            <div style={{ color: 'var(--text-secondary)', fontSize: 13 }}>
              {effectiveBrowseMode === 'folders' &&
              folderData &&
              folderData.subfolders.length > 0 ? (
                <>
                  <strong className="mono" style={{ color: 'var(--text-primary)' }}>
                    {folderData.subfolders.length.toLocaleString()}
                  </strong>{' '}
                  {folderData.subfolders.length === 1 ? 'folder' : 'folders'}
                  {' · '}
                  <strong className="mono" style={{ color: 'var(--text-primary)' }}>
                    {folderData.total_asset_count.toLocaleString()}
                  </strong>{' '}
                  assets
                  {total > 0 && (
                    <span style={{ color: 'var(--text-muted)' }}> ({total.toLocaleString()} here)</span>
                  )}
                </>
              ) : (
                <>
                  <strong className="mono" style={{ color: 'var(--text-primary)' }}>
                    {total.toLocaleString()}
                  </strong>{' '}
                  assets
                </>
              )}
              {searchQuery.trim() && (
                <span>
                  {' '}
                  matching <span className="badge badge-accent">&ldquo;{searchQuery.trim()}&rdquo;</span>

                </span>
              )}
              {archiveTotal > 0 && (
                <span> · {archiveTotal.toLocaleString()} archive {archiveTotal === 1 ? 'member' : 'members'}</span>
              )}
            </div>
          </div>

          <details className="library-view-menu">
            <summary className="btn btn-sm"><LayoutGrid size={13} /> View <ChevronDown size={13} /></summary>
            <div className="library-view-options" aria-label="Display and library options">
            {user?.role === 'admin' && facets && facets.libraries.length > 0 && (() => {
              const targetLib = libraryId
                ? facets.libraries.find((l) => l.id === libraryId)
                : facets.libraries.length === 1
                  ? facets.libraries[0]
                  : null;
              if (!targetLib) return null;
              const hasScanned = targetLib.count > 0;
              return (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => triggerScanForSelectedLibrary(targetLib.id)}
                  title={
                    hasScanned
                      ? `Incrementally rescan "${targetLib.name}" for new or changed assets`
                      : `Scan "${targetLib.name}" to import assets`
                  }
                >
                  <RefreshCw size={13} /> {hasScanned ? 'Rescan' : 'Scan'}
                </button>
              );
            })()}

            {!isGuest && selectableItems.length > 0 && (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  if (selected.size === selectableItems.length) setSelected(new Set());
                  else setSelected(new Set(selectableItems.map((a) => a.id)));
                }}
              >
                {selected.size === selectableItems.length ? 'Deselect page' : 'Select page'}
              </button>
            )}

            <select
              className="select"
              aria-label="Search mode"
              style={{ height: 32, padding: '0 10px' }}
              value={searchMode}
              onChange={(e) => updateParams({ mode: e.target.value === 'keyword' ? null : e.target.value })}
            >
              <option value="keyword">Mode: Keyword</option>
              <option value="hybrid">Mode: Hybrid</option>
              <option value="semantic">Mode: Semantic</option>
            </select>
            {fallbackReason && searchMode !== 'keyword' && (
              <span className="badge badge-neutral">
                {fallbackReason === 'precise_filename_uses_keyword' ? 'Using filename search' :
                  fallbackReason === 'query_contains_local_or_sensitive_text' ? 'Using keyword search for local terms' :
                    `Using ${actualMode}`}
              </span>
            )}
            {!isGuest && (activeFilterCount > 0 || searchQuery.trim()) && (
              <button type="button" className="btn btn-sm" onClick={() => setSmartModalOpen(true)}>
                <FolderPlus size={13} /> Save Smart View
              </button>
            )}
            {!isGuest && lastBatchId && (
              <button type="button" className="btn btn-sm" onClick={undoLastBulk}>
                <RotateCcw size={13} /> Undo Bulk Edit
              </button>
            )}
            <select
              className="select"
              aria-label="Sort assets"
              style={{ height: 32, padding: '0 10px' }}
              value={sort}
              onChange={(e) => updateParams({ sort: e.target.value === 'recent' ? null : e.target.value })}
            >
              <option value="recent">Sort: Recently Indexed</option>
              <option value="relevance">Sort: Relevance</option>
              <option value="name_asc">Sort: Name (A–Z)</option>
              <option value="name_desc">Sort: Name (Z–A)</option>
              <option value="size_desc">Sort: Largest First</option>
              <option value="size_asc">Sort: Smallest First</option>
              <option value="popular">Sort: Most Popular</option>
              <option value="modified_desc">Sort: Recently Modified</option>
            </select>

            {shelf === 'all' && (
              <select
                className="select"
                aria-label="Results per page"
                style={{ height: 32, padding: '0 10px' }}
                value={pageSize}
                onChange={(e) => updateParams({ page_size: e.target.value === '36' ? null : e.target.value })}
              >
                <option value={24}>24 / page</option>
                <option value={36}>36 / page</option>
                <option value={72}>72 / page</option>
              </select>
            )}

            {viewMode === 'grid' && (
              <>
                <select
                  className="select"
                  aria-label="Thumbnail size"
                  style={{ height: 32, padding: '0 10px' }}
                  value={thumbSize}
                  onChange={(e) => setThumbSize(e.target.value as 'sm' | 'md' | 'lg')}
                  title="Thumbnail size"
                >
                  <option value="sm">Small grid</option>
                  <option value="md">Medium grid</option>
                  <option value="lg">Large grid</option>
                </select>
                <select
                  className="select"
                  aria-label="Card backdrop"
                  style={{ height: 32, padding: '0 10px' }}
                  value={cardBackdrop}
                  onChange={(e) => setCardBackdrop(e.target.value as 'dark' | 'mid' | 'checker')}
                  title="Thumbnail backdrop for transparent icons and SVGs"
                >
                  <option value="dark">Backdrop: Dark</option>
                  <option value="mid">Backdrop: Neutral</option>
                  <option value="checker">Backdrop: Grid</option>
                </select>
              </>
            )}

            <div style={{ display: 'flex', border: '1px solid var(--border-default)', borderRadius: 'var(--radius-sm)', overflow: 'hidden' }}>
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                style={{ borderRadius: 0, background: viewMode === 'grid' ? 'var(--bg-hover)' : undefined }}
                onClick={() => updateParams({ view: null }, false)}
                title="Grid view"
                aria-label="Grid view"
                aria-pressed={viewMode === 'grid'}
              >
                <LayoutGrid size={14} />
              </button>
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                style={{ borderRadius: 0, background: viewMode === 'list' ? 'var(--bg-hover)' : undefined }}
                onClick={() => updateParams({ view: 'list' }, false)}
                title="List view"
                aria-label="List view"
                aria-pressed={viewMode === 'list'}
              >
                <List size={14} />
              </button>
            </div>
            </div>
          </details>
        </div>

        {shelf === 'all' && (folder !== '' || (effectiveBrowseMode === 'folders' && (folderData?.subfolders.length ?? 0) > 0)) && (
          <nav className="folder-breadcrumbs" aria-label="Folder breadcrumbs">
            <div className="folder-breadcrumbs-trail">
              <button
                type="button"
                className={`breadcrumb-btn ${!folder ? 'current' : ''}`}
                onClick={() => navigateFolder(null)}
              >
                <Folder size={13} /> All Folders
              </button>
              {(folderData?.breadcrumbs && folderData.current_folder.toLowerCase() === folder.toLowerCase()
                ? folderData.breadcrumbs
                : folder
                    .split('/')
                    .filter(Boolean)
                    .map((seg, i, arr) => ({ name: seg, path: arr.slice(0, i + 1).join('/') }))
              ).map((crumb, idx, arr) => (
                <React.Fragment key={crumb.path}>
                  <ChevronRight size={13} className="breadcrumb-sep" />
                  <button
                    type="button"
                    className={`breadcrumb-btn ${idx === arr.length - 1 ? 'current' : ''}`}
                    onClick={() => navigateFolder(crumb.path)}
                  >
                    {crumb.name}
                  </button>
                </React.Fragment>
              ))}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              {folder && (
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  onClick={() => {
                    const parts = folder.split('/').filter(Boolean);
                    parts.pop();
                    navigateFolder(parts.length ? parts.join('/') : null);
                  }}
                >
                  <CornerLeftUp size={13} /> Up
                </button>
              )}
              {effectiveBrowseMode === 'folders' &&
                folderData &&
                folderData.total_asset_count > folderData.direct_asset_count && (
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    onClick={() => updateParams({ browse: 'all' })}
                  >
                    Show all {folderData.total_asset_count.toLocaleString()} flat
                  </button>
                )}
            </div>
          </nav>
        )}

        {shelf === 'all' &&
          folder !== '' &&
          folderData &&
          folderData.current_folder.toLowerCase() === folder.toLowerCase() &&
          (folderData.current_formats?.length ?? 0) > 0 && (
            <div className="folder-context-bar" aria-label="Folder summary and quick formats">
              <div className="folder-context-meta">
                {folderData.current_dominant_category && (
                  <span className="badge badge-neutral">
                    <span
                      className="filter-dot"
                      style={{ background: folderData.current_dominant_category.color, width: 6, height: 6 }}
                    />
                    {folderData.current_dominant_category.name}
                  </span>
                )}
                <span>
                  <strong className="mono" style={{ color: 'var(--text-primary)' }}>
                    {folderData.total_asset_count.toLocaleString()}
                  </strong>{' '}
                  {folderData.total_asset_count === 1 ? 'item' : 'items'}
                </span>
                {(folderData.current_total_size_bytes ?? 0) > 0 && (
                  <span className="mono">{formatBytes(folderData.current_total_size_bytes || 0)}</span>
                )}
              </div>
              <div className="folder-format-chips" role="group" aria-label="Filter folder by format">
                <button
                  type="button"
                  className={`type-pill ${!pkgFormat ? 'active' : ''}`}
                  onClick={() => updateParams({ package_format: null })}
                >
                  All formats
                </button>
                {folderData.current_formats!.slice(0, 8).map((f) => (
                  <button
                    key={f.format}
                    type="button"
                    className={`type-pill ${pkgFormat === f.format ? 'active' : ''}`}
                    onClick={() =>
                      updateParams({ package_format: pkgFormat === f.format ? null : f.format })
                    }
                  >
                    <span>{formatFormatLabel(f.format)}</span>
                    <span className="type-pill-count">{f.count.toLocaleString()}</span>
                  </button>
                ))}
              </div>
            </div>
          )}

        {(() => {
          const currentSubfolders =
            effectiveBrowseMode === 'folders' &&
            page === 1 &&
            folderData &&
            folderData.current_folder.toLowerCase() === folder.toLowerCase()
              ? folderData.subfolders
              : [];
          const isBusy =
            loading || (effectiveBrowseMode === 'folders' && folderLoading && currentSubfolders.length === 0 && items.length === 0);

          if (isBusy) {
            return (
              <div className={`asset-grid size-${thumbSize}`} aria-busy="true" aria-label="Loading assets">
                {Array.from({ length: 12 }).map((_, i) => (
                  <div key={i} className="skeleton-card">
                    <div className="skeleton-shimmer" style={{ aspectRatio: '16 / 10' }} />
                    <div style={{ padding: '12px', display: 'flex', flexDirection: 'column', gap: 8 }}>
                      <div className="skeleton-shimmer" style={{ height: 14, width: '78%', borderRadius: 4 }} />
                      <div className="skeleton-shimmer" style={{ height: 11, width: '48%', borderRadius: 4 }} />
                    </div>
                  </div>
                ))}
              </div>
            );
          }

          if (items.length === 0 && currentSubfolders.length === 0) {
            if (archiveMembers.length > 0) return null;
            return (
              <div className="empty-state">
                <h3>No assets found</h3>
                <p>
                  {activeFilterCount > 0 || searchQuery
                    ? 'Try clearing a filter or broadening your search.'
                    : 'Add or scan a library in Storage & Libraries to populate your catalog.'}
                </p>
                {activeFilterCount > 0 && (
                  <button type="button" className="btn btn-primary" onClick={clearFilters}>
                    Clear Filters
                  </button>
                )}
              </div>
            );
          }

          if (viewMode === 'grid') {
            return (
              <>
                {currentSubfolders.length > 0 && (
                  <div style={{ marginBottom: items.length > 0 ? 22 : 0 }}>
                    {items.length > 0 && (
                      <h2 className="folder-section-heading">
                        <Folder size={13} /> Folders ({currentSubfolders.length})
                      </h2>
                    )}
                    <div className={`asset-grid size-${thumbSize}`}>
                      {currentSubfolders.map((sub) => (
                        <FolderCard key={sub.path} folder={sub} onOpen={navigateFolder} />
                      ))}
                    </div>
                  </div>
                )}
                {items.length > 0 && (
                  <div>
                    {currentSubfolders.length > 0 && (
                      <h2 className="folder-section-heading">
                        Files in this folder ({total.toLocaleString()})
                      </h2>
                    )}
                    <div className={`asset-grid size-${thumbSize}`}>
                      {items.map((a) => (
                        <AssetCard
                          key={a.id}
                          asset={a}
                          selected={!isGuest && selected.has(a.id)}
                          showSelect={!isGuest && !a.virtual_item}
                          backdrop={cardBackdrop}
                          isPlayingAudio={playingAudioId === a.id}
                          onToggleAudio={toggleInlineAudio}
                          onToggleSelect={isGuest || a.virtual_item ? undefined : toggleSelect}
                          onToggleFavorite={isGuest ? undefined : toggleFavorite}
                          onCopyPath={copyPath}
                        />
                      ))}
                    </div>
                  </div>
                )}
              </>
            );
          }

          return (
            <div className="data-table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    {!isGuest && (
                      <th style={{ width: 34 }}>
                        <span className="sr-only">Select</span>
                      </th>
                    )}
                    <th>Asset</th>
                    <th>Category</th>
                    <th>Format</th>
                    <th>UE Versions</th>
                    <th>Size</th>
                    <th>Modified</th>
                    <th style={{ textAlign: 'right' }}>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {currentSubfolders.map((sub) => (
                    <tr
                      key={`folder:${sub.path}`}
                      style={{ cursor: 'pointer' }}
                      onClick={() => navigateFolder(sub.path)}
                    >
                      {!isGuest && <td />}
                      <td>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 11 }}>
                          <span className="list-thumb" aria-hidden="true">
                            {sub.preview_urls[0] ? (
                              <img src={sub.preview_urls[0]} alt="" loading="lazy" />
                            ) : (
                              <Folder
                                size={18}
                                style={{ color: sub.dominant_category?.color || 'var(--accent)' }}
                              />
                            )}
                          </span>
                          <div style={{ minWidth: 0 }}>
                            <div style={{ fontWeight: 600, color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: 6 }}>
                              <Folder size={13} style={{ color: sub.dominant_category?.color || 'var(--accent)' }} />
                              {sub.name}
                            </div>
                            <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                              {sub.summary}
                              {sub.subfolder_count > 0 ? ` · ${sub.subfolder_count} subfolders` : ''}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td>
                        {sub.dominant_category && (
                          <span className="badge badge-neutral">
                            <span className="filter-dot" style={{ background: sub.dominant_category.color }} />
                            {sub.dominant_category.name}
                          </span>
                        )}
                      </td>
                      <td>
                        <span className="badge badge-neutral">Folder</span>
                      </td>
                      <td>—</td>
                      <td className="mono">{formatBytes(sub.total_size_bytes)}</td>
                      <td style={{ color: 'var(--text-muted)' }}>—</td>
                      <td style={{ textAlign: 'right' }}>
                        <button
                          type="button"
                          className="btn btn-sm btn-ghost"
                          onClick={(e) => {
                            e.stopPropagation();
                            navigateFolder(sub.path);
                          }}
                        >
                          Open <ChevronRight size={13} />
                        </button>
                      </td>
                    </tr>
                  ))}
                  {items.map((a) => (
                    <tr key={a.id}>
                      {!isGuest && (
                        <td>
                          {!a.virtual_item && <input
                            type="checkbox"
                            aria-label={`Select ${a.title}`}
                            checked={selected.has(a.id)}
                            onChange={(e) => toggleSelect(a.id, (e.nativeEvent as MouseEvent).shiftKey)}
                          />}
                        </td>
                      )}
                      <td>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 11 }}>
                          <Link to={assetPagePath(a)} className="list-thumb" aria-hidden="true" tabIndex={-1}>
                            {a.primary_preview_url ? (
                              <img src={a.primary_preview_url} alt="" loading="lazy" />
                            ) : (
                              <span
                                className="filter-dot"
                                style={{ background: a.category?.color || 'var(--text-muted)', width: 10, height: 10 }}
                              />
                            )}
                          </Link>
                          <div style={{ minWidth: 0 }}>
                            <Link to={assetPagePath(a)} style={{ fontWeight: 600, color: 'var(--text-primary)' }}>
                              {a.title}
                            </Link>
                            <div style={{ fontSize: 11.5, color: 'var(--text-muted)', display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                              <span>{a.publisher || 'Unknown publisher'}</span>
                              {a.subcategory && a.subcategory !== a.publisher && (
                                <span style={{ opacity: 0.85 }}>· {a.subcategory}</span>
                              )}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td>
                        {a.category && (
                          <span className="badge badge-neutral">
                            <span className="filter-dot" style={{ background: a.category.color }} />
                            {a.category.name}
                          </span>
                        )}
                      </td>
                      <td><span className="badge badge-neutral">{formatFormatLabel(a.package_format)}</span></td>
                      <td>
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                          {a.ue_versions.slice(0, 3).map((v) => (
                            <span key={v} className="ue-pill">UE {v}</span>
                          ))}
                        </div>
                      </td>
                      <td className="mono">{formatBytes(a.total_size_bytes)}</td>
                      <td style={{ color: 'var(--text-secondary)', whiteSpace: 'nowrap' }}>
                        {a.source_mtime ? formatDate(new Date(a.source_mtime * 1000).toISOString()) : '—'}
                      </td>
                      <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                        {a.audio_preview_url && STREAMABLE_AUDIO_FORMATS.has((a.package_format || '').toLowerCase()) &&
                          a.availability_status === 'available' && (
                            <button
                              type="button"
                              className="btn btn-sm btn-ghost btn-icon"
                              onClick={() => toggleInlineAudio(a)}
                              title={playingAudioId === a.id ? 'Pause audio' : 'Play audio'}
                              aria-label={playingAudioId === a.id ? `Pause ${a.title}` : `Play ${a.title}`}
                              aria-pressed={playingAudioId === a.id}
                              style={playingAudioId === a.id ? { color: 'var(--accent)' } : undefined}
                            >
                              {playingAudioId === a.id ? <Pause size={14} /> : <Play size={14} />}
                            </button>
                          )}
                        <button
                          type="button"
                          className="btn btn-sm btn-ghost btn-icon"
                          onClick={() => copyPath(a.display_path)}
                          title="Copy network path"
                          aria-label={`Copy network path for ${a.title}`}
                        >
                          <Copy size={14} />
                        </button>
                        {!isGuest && (
                          <button
                            type="button"
                            className="btn btn-sm btn-ghost btn-icon"
                            onClick={() => toggleFavorite(a.id)}
                            title={(a.photo_group?.is_favorite ?? a.is_favorite) ? 'Remove favorite' : 'Add to favorites'}
                            aria-pressed={a.photo_group?.is_favorite ?? a.is_favorite}
                            aria-label={`Favorite ${a.title}`}
                          >
                            <Heart size={14} fill={(a.photo_group?.is_favorite ?? a.is_favorite) ? 'currentColor' : 'none'} />
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        })()}

        {!loading && archiveMembers.length > 0 && (
          <section aria-label="Archive members">
            <h2 className="folder-section-heading"><FileArchive size={15} /> Archive members</h2>
            <ul className="zip-component-list">
              {archiveMembers.map((member) => (
                <li key={member.id}>
                  <Link to={`/assets/${member.container_asset_id}?zip=${encodeURIComponent(member.member_key)}`}>
                    {member.member_key}
                  </Link>
                  <small>{member.container_title}{member.size_bytes === null ? '' : ` · ${formatBytes(member.size_bytes)}`}</small>
                </li>
              ))}
            </ul>
          </section>
        )}
        {shelf === 'all' && totalPages > 1 && (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 12, marginTop: 28 }}>
            <button
              type="button"
              className="btn btn-sm"
              disabled={page <= 1}
              onClick={() => updateParams({ page: page - 1 <= 1 ? null : String(page - 1) }, false)}
            >
              <ChevronLeft size={14} /> Previous
            </button>
            <span style={{ color: 'var(--text-secondary)', fontSize: 13 }}>
              Page <strong className="mono" style={{ color: 'var(--text-primary)' }}>{page}</strong> of{' '}
              <span className="mono">{totalPages}</span>
            </span>
            <button
              type="button"
              className="btn btn-sm"
              disabled={page >= totalPages}
              onClick={() => updateParams({ page: String(page + 1) }, false)}
            >
              Next <ChevronRight size={14} />
            </button>
          </div>
        )}
      </main>

      {!isGuest && selected.size > 0 && (
        <div className="bulk-bar" role="region" aria-label="Bulk actions">
          <strong className="mono" style={{ fontSize: 13 }}>{selected.size} selected</strong>

          <div style={{ display: 'flex', gap: 5 }}>
            <input
              className="input"
              aria-label="Bulk tag name"
              style={{ height: 32, width: 130, padding: '0 8px' }}
              placeholder="Add tag…"
              value={bulkTagInput}
              onChange={(e) => setBulkTagInput(e.target.value)}
            />
            <button
              type="button"
              className="btn btn-sm"
              disabled={!bulkTagInput.trim()}
              onClick={() => previewBulk('add_tags', { tag_names: bulkTagInput.split(',').map((s) => s.trim()) })}
            >
              <TagIcon size={12} /> Tag
            </button>
          </div>

          <div style={{ display: 'flex', gap: 5 }}>
            <select
              className="select"
              aria-label="Bulk target collection"
              style={{ height: 32, padding: '0 8px' }}
              value={bulkCollectionId}
              onChange={(e) => setBulkCollectionId(e.target.value)}
            >
              <option value="">Collection…</option>
              {collections.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
            <button
              type="button"
              className="btn btn-sm"
              disabled={!bulkCollectionId}
              onClick={() => previewBulk('add_to_collection', { collection_id: bulkCollectionId })}
            >
              <FolderPlus size={12} /> Add
            </button>
          </div>

          {facets && (
            <div style={{ display: 'flex', gap: 5 }}>
              <select
                className="select"
                aria-label="Bulk target category"
                style={{ height: 32, padding: '0 8px' }}
                value={bulkCategorySlug}
                onChange={(e) => setBulkCategorySlug(e.target.value)}
              >
                <option value="">Category…</option>
                {facets.categories.map((c) => (
                  <option key={c.slug} value={c.slug}>{c.name}</option>
                ))}
              </select>
              <button
                type="button"
                className="btn btn-sm"
                disabled={!bulkCategorySlug}
                onClick={() => previewBulk('set_category', { category_slug: bulkCategorySlug })}
              >
                Move
              </button>
            </div>
          )}

          {user?.role === 'admin' && (
            <>
              <div style={{ display: 'flex', gap: 5 }}>
                <input
                  className="input"
                  aria-label="Bulk publisher name"
                  style={{ height: 32, width: 135, padding: '0 8px' }}
                  placeholder="Set publisher…"
                  value={bulkPublisherInput}
                  onChange={(e) => setBulkPublisherInput(e.target.value)}
                />
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={!bulkPublisherInput.trim()}
                  onClick={() => previewBulk('set_publisher', { publisher: bulkPublisherInput.trim() })}
                >
                  Apply
                </button>
              </div>
              <button type="button" className="btn btn-sm" onClick={() => runBulk('reindex')}>
                <RefreshCw size={12} /> Reindex
              </button>
              <button type="button" className="btn btn-sm" onClick={() => runBulk('enrich')}>
                Enrich
              </button>
            </>
          )}

          <button
            type="button"
            className="btn btn-sm btn-ghost btn-icon"
            aria-label="Clear selection"
            onClick={() => setSelected(new Set())}
          >
            <X size={14} />
          </button>
        </div>
      )}

      {imageSearchOpen && (
        <ImageSearchDialog
          libraries={facets?.libraries ?? []}
          initialLibraryId={libraryId}
          librarySetId={setId}
          isAdmin={user?.role === 'admin'}
          onClose={() => {
            setImageSearchOpen(false);
            imageSearchTrigger.current?.focus();
          }}
        />
      )}

      <Modal
        open={Boolean(bulkPreview)}
        onClose={() => setBulkPreview(null)}
        title="Preview Bulk Change"
        footer={
          <>
            <button type="button" className="btn" onClick={() => setBulkPreview(null)}>Cancel</button>
            <button
              type="button"
              className="btn btn-primary"
              disabled={!bulkPreview || bulkPreview.data.target_count === 0}
              onClick={() => bulkPreview && runBulk(bulkPreview.action, bulkPreview.extra)}
            >
              Apply to {bulkPreview?.data.affected_count ?? 0} item(s)
            </button>
          </>
        }
      >
        {bulkPreview && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
              Action: <strong>{bulkPreview.action.replace(/_/g, ' ')}</strong> ·{' '}
              {bulkPreview.data.reversible ? 'Reversible (audit + undo)' : 'Non-reversible'}
            </div>
            {bulkPreview.data.warnings.map((w, idx) => (
              <div key={idx} className="badge badge-danger">{w}</div>
            ))}
            <div className="data-table-wrap" style={{ maxHeight: 260, overflowY: 'auto' }}>
              <table className="data-table">
                <thead>
                  <tr><th>Asset</th><th>Before</th><th>After</th></tr>
                </thead>
                <tbody>
                  {bulkPreview.data.changes.map((c) => (
                    <tr key={c.asset_id}>
                      <td>{c.title}</td>
                      <td className="mono" style={{ fontSize: 12 }}>
                        {Array.isArray(c.before) ? c.before.join(', ') || '—' : String(c.before)}
                      </td>
                      <td className="mono" style={{ fontSize: 12 }}>
                        {Array.isArray(c.after) ? c.after.join(', ') || '—' : String(c.after)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={smartModalOpen}
        onClose={() => setSmartModalOpen(false)}
        title="Save Smart Collection"
        footer={
          <>
            <button type="button" className="btn" onClick={() => setSmartModalOpen(false)}>Cancel</button>
            <button type="submit" form="save-smart-col-form" className="btn btn-primary">Save</button>
          </>
        }
      >
        <form id="save-smart-col-form" onSubmit={saveSmartCollection} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div className="field">
            <label htmlFor="smart-col-name">Name</label>
            <input
              id="smart-col-name"
              className="input"
              placeholder="e.g. Dark Metal Textures"
              value={smartName}
              onChange={(e) => setSmartName(e.target.value)}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="smart-col-scope">Visibility</label>
            <select id="smart-col-scope" className="select" value={smartScope} onChange={(e) => setSmartScope(e.target.value as any)}>
              <option value="team">Team (re-evaluated per viewer)</option>
              <option value="project">Project</option>
              <option value="personal">Personal</option>
            </select>
          </div>
        </form>
      </Modal>
    </div>
  );
};
