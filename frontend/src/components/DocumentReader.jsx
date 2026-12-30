import React, { useState, useEffect, useMemo, useRef, useCallback, lazy, Suspense } from 'react';
import {
  Braces,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  Copy,
  Download,
  Edit3,
  FileText,
  Info,
  Minus,
  Plus,
  Redo2,
  Save,
  Search,
  Table2,
  Undo2,
  X,
} from 'lucide-react';
import { formatWorkingCopySaveFeedback } from '../utils/workingCopyState.js';
import SpreadsheetViewer from './document_viewers/SpreadsheetViewer';
import SlideDeckViewer from './document_viewers/SlideDeckViewer';
import ImageOcrViewer from './document_viewers/ImageOcrViewer';
import FaithfulHtmlViewer from './document_viewers/FaithfulHtmlViewer';
const loadPdfViewer = () => import('./document_viewers/PdfOverlayViewer');
const loadDocxViewer = () => import('./document_viewers/DocxRawViewer');
const PdfOverlayViewer = lazy(loadPdfViewer);
const PdfThumbnail = lazy(() => loadPdfViewer().then((m) => ({ default: m.PdfThumbnail })));
const DocxRawViewer = lazy(loadDocxViewer);
const DocxThumbnail = lazy(() => loadDocxViewer().then((m) => ({ default: m.DocxThumbnail })));
import './DocumentReader.css';

const PAGE_WEIGHT_BUDGET = 2200;
const BASE_PAGE_WIDTH = 680;
const BASE_PAGE_HEIGHT = 961; // Fixed A4 page sheet proportions (1 : 1.4135)
const ZOOM_PRESETS = [50, 75, 100, 125, 150, 200];

function parseBlocks(rawText, joinWrappedLines = false) {
  if (!rawText) return [];
  const text = joinWrappedLines
    ? rawText.replace(/([^\n])\n(?!\n|#{1,6}\s|[-*+]\s|\d+\.\s|```|>|\|)/g, '$1 ')
    : rawText;

  const lines = text.split('\n');
  const blocks = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    if (/^##\s*page\s+\d+\s*$/i.test(trimmed)) {
      blocks.push({ type: 'page_break' });
      i++;
      continue;
    }

    if (trimmed.startsWith('```')) {
      const codeLines = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      blocks.push({ type: 'code', content: codeLines.join('\n'), weight: Math.max(180, codeLines.join('\n').length) });
      continue;
    }

    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      blocks.push({ type: 'hr', weight: 40 });
      i++;
      continue;
    }

    const hMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (hMatch) {
      blocks.push({ type: 'heading', level: hMatch[1].length, text: hMatch[2].trim(), weight: 120 });
      i++;
      continue;
    }

    if (trimmed.startsWith('>')) {
      const qLines = [];
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        qLines.push(lines[i].trim().replace(/^>\s?/, ''));
        i++;
      }
      const qText = qLines.join(' ');
      blocks.push({ type: 'blockquote', text: qText, weight: Math.max(100, qText.length) });
      continue;
    }

    if (trimmed.startsWith('|') && i + 1 < lines.length && /^\|?[\s:-]+\|/.test(lines[i + 1].trim())) {
      const parseRow = (rowStr) =>
        rowStr.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
      const headers = parseRow(trimmed);
      const aligns = parseRow(lines[i + 1]).map((sep) => {
        if (sep.startsWith(':') && sep.endsWith(':')) return 'center';
        if (sep.endsWith(':')) return 'right';
        return 'left';
      });
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        rows.push(parseRow(lines[i]));
        i++;
      }
      blocks.push({ type: 'table', headers, aligns, rows, weight: 160 + rows.length * 90 });
      continue;
    }

    if (/^([-*+]\s|\d+\.\s)/.test(trimmed)) {
      const ordered = /^\d+\.\s/.test(trimmed);
      const startMatch = trimmed.match(/^(\d+)\./);
      const start = startMatch ? Number(startMatch[1]) : 1;
      const items = [];
      while (i < lines.length && /^(\s*[-*+]\s|\s*\d+\.\s)/.test(lines[i])) {
        const cur = lines[i].trim();
        items.push(cur.replace(/^([-*+]|\d+\.)\s+/, ''));
        i++;
      }
      blocks.push({ type: 'list', ordered, start, items, weight: 80 + items.join(' ').length });
      continue;
    }

    const pLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,3}\s|```|>|[-*+]\s|\d+\.\s|\|)/.test(lines[i].trim())
    ) {
      pLines.push(lines[i].trim());
      i++;
    }
    const pText = pLines.join(' ');
    blocks.push({ type: 'paragraph', text: pText, weight: Math.max(70, pText.length) });
  }

  return blocks;
}

function paginateBlocks(blocks) {
  if (!blocks.length) return [];
  const pages = [];
  let current = [];
  let weight = 0;

  for (let idx = 0; idx < blocks.length; idx++) {
    const blk = blocks[idx];
    if (blk.type === 'page_break') {
      const onlyTopTitle = pages.length === 0 && current.length === 1 && current[0].type === 'heading' && current[0].level === 1;
      if (current.length > 0 && !onlyTopTitle) {
        pages.push(current);
        current = [];
        weight = 0;
      }
      continue;
    }

    const nextWeight = weight + blk.weight;
    const isOrphanHeading = blk.type === 'heading' && idx + 1 < blocks.length && nextWeight + blocks[idx + 1].weight > PAGE_WEIGHT_BUDGET;
    if ((nextWeight > PAGE_WEIGHT_BUDGET || isOrphanHeading) && current.length > 0) {
      pages.push(current);
      current = [blk];
      weight = blk.weight;
    } else {
      current.push(blk);
      weight = nextWeight;
    }
  }
  if (current.length > 0) pages.push(current);
  return pages;
}

function escapeRegExp(str) {
  return String(str).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function highlightText(text, searchRegex) {
  if (!text || !searchRegex) return text;
  const pieces = String(text).split(searchRegex);
  if (pieces.length <= 1) return text;
  return pieces.map((piece, idx) =>
    idx % 2 === 1 ? (
      <mark key={idx} className="trulin-dv-mark">
        {piece}
      </mark>
    ) : (
      piece
    )
  );
}

function renderInline(text, searchRegex = null) {
  if (!text) return null;
  const parts = String(text).split(/(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*|\[[^\]]+\]\([^)]+\))/g);
  return parts.map((part, idx) => {
    if (part.startsWith('**') && part.endsWith('**')) {
      return <strong key={idx}>{highlightText(part.slice(2, -2), searchRegex)}</strong>;
    }
    if (part.startsWith('*') && part.endsWith('*')) {
      return <em key={idx}>{highlightText(part.slice(1, -1), searchRegex)}</em>;
    }
    if (part.startsWith('`') && part.endsWith('`')) {
      return <code key={idx}>{highlightText(part.slice(1, -1), searchRegex)}</code>;
    }
    const linkMatch = part.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
    if (linkMatch) {
      return (
        <a key={idx} href={linkMatch[2]} target="_blank" rel="noopener noreferrer">
          {highlightText(linkMatch[1], searchRegex)}
        </a>
      );
    }
    return highlightText(part, searchRegex);
  });
}

function stripMarkdown(text) {
  return String(text || '')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/\*([^*]+)\*/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1');
}

function claimsToCsv(claims) {
  const cols = ['id', 'subject', 'predicate', 'object', 'claim_text', 'status', 'claim_type', 'evidence'];
  const esc = (val) => `"${String(val ?? '').replace(/"/g, '""')}"`;
  const rows = [cols.join(',')];
  for (const c of claims) {
    const ev = c.evidence?.[0]?.text_span || '';
    rows.push(
      [c.id, c.subject, c.predicate, c.object_value ?? c.object, c.claim_text, c.status, c.claim_type, ev]
        .map(esc)
        .join(',')
    );
  }
  return rows.join('\n');
}

function canonicalToBlocks(structuredDoc) {
  const items = structuredDoc?.structure;
  if (!Array.isArray(items) || items.length === 0) return [];
  const out = [];
  for (const blk of items) {
    const bt = blk.block_type;
    const txt = (blk.text || '').trim();
    if (bt === 'page_break') {
      continue;
    }
    if (bt === 'heading' && txt) {
      out.push({ id: blk.id, type: 'heading', level: Math.min(3, Math.max(1, blk.heading_level || 2)), text: txt, weight: 120 });
    } else if (bt === 'table' && blk.table_data) {
      const headers = blk.table_data.headers || [];
      const rows = blk.table_data.rows || [];
      const aligns = headers.map(() => 'left');
      out.push({ id: blk.id, type: 'table', headers, aligns, rows, weight: 160 + rows.length * 90 });
    } else if (bt === 'quote' && txt) {
      out.push({ id: blk.id, type: 'blockquote', text: txt, weight: Math.max(100, txt.length) });
    } else if (bt === 'code_block' && txt) {
      out.push({ id: blk.id, type: 'code', content: txt, weight: Math.max(180, txt.length) });
    } else if (txt) {
      out.push({
        id: blk.id,
        type: 'paragraph',
        text: txt,
        indentation: blk.indentation || 0,
        isBold: Boolean(blk.formatting?.bold),
        weight: Math.max(70, txt.length),
      });
    }
  }
  return out;
}

export default function DocumentReader({
  title,
  content,
  loading = false,
  fileHref,
  joinWrappedLines = false,
  claims = null,
  showHeader = false,
  docType = 'PDF',
  statusLabel = 'Processed Successfully',
  versionLabel = 'v1.0',
  onClose = null,
  structuredDoc = null,
  onSaveStructured = null,
  initialViewMode = null,
}) {
  const [activePage, setActivePage] = useState(1);
  const [pageInput, setPageInput] = useState('1');
  const [zoomMode, setZoomMode] = useState(100); // 'fit' | number (default 100%)
  const [fitScale, setFitScale] = useState(1);
  const [zoomMenuOpen, setZoomMenuOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [sidebarWidth, setSidebarWidth] = useState(132);
  const [isResizingSidebar, setIsResizingSidebar] = useState(false);
  const [copiedText, setCopiedText] = useState(false);
  const [viewMode, setViewMode] = useState(initialViewMode || (fileHref ? 'original' : 'structured')); // 'original' | 'structured' | 'faithful' | 'overlay' | 'edit'
  const [viewMenuOpen, setViewMenuOpen] = useState(false);
  const [selectedBlockId, setSelectedBlockId] = useState(null);
  const [originalPdfPages, setOriginalPdfPages] = useState([]);
  const [originalDocxPages, setOriginalDocxPages] = useState([]);
  const [originalFileState, setOriginalFileState] = useState({
    loading: Boolean(fileHref),
    mime: '',
    pdfBytes: null,
    docxBytes: null,
  });
  const [editBlocks, setEditBlocks] = useState([]);
  const [undoStack, setUndoStack] = useState([]);
  const [redoStack, setRedoStack] = useState([]);
  const [savingEdit, setSavingEdit] = useState(false);
  const [saveFeedback, setSaveFeedback] = useState('');

  // Find bar state
  const [findOpen, setFindOpen] = useState(false);
  const [findQuery, setFindQuery] = useState('');
  const [matchCount, setMatchCount] = useState(0);
  const [activeMatchIdx, setActiveMatchIdx] = useState(0);

  const canvasRef = useRef(null);
  const zoomRef = useRef(null);
  const viewMenuRef = useRef(null);
  const exportRef = useRef(null);
  const findInputRef = useRef(null);
  const pageRefs = useRef([]);
  const originalPageRefs = useRef([]);
  const originalDocxPageRefs = useRef([]);
  const thumbRefs = useRef([]);

  const pages = useMemo(() => {
    const canonBlocks = canonicalToBlocks(structuredDoc);
    if (canonBlocks.length > 0) {
      return paginateBlocks(canonBlocks);
    }
    return paginateBlocks(parseBlocks(content, joinWrappedLines));
  }, [structuredDoc, content, joinWrappedLines]);
  const scale = zoomMode === 'fit' ? fitScale : zoomMode / 100;
  const safeTitle = (title || 'document').replace(/[^a-zA-Z0-9._-]+/g, '_');

  const searchRegex = useMemo(() => {
    const q = findQuery.trim();
    if (!findOpen || !q) return null;
    try {
      return new RegExp(`(${escapeRegExp(q)})`, 'gi');
    } catch {
      return null;
    }
  }, [findOpen, findQuery]);

  // Fit-to-width observer (keeps Fit mode crisp and readable)
  useEffect(() => {
    const el = canvasRef.current;
    if (!el) return;
    const updateFit = () => {
      const availW = Math.max(320, el.clientWidth - 48);
      const wScale = Math.min(1.35, Math.max(0.55, availW / BASE_PAGE_WIDTH));
      setFitScale(wScale);
    };
    updateFit();
    const ro = new ResizeObserver(updateFit);
    ro.observe(el);
    return () => ro.disconnect();
  }, [sidebarOpen]);

  // Scroll-spy for active page
  useEffect(() => {
    const el = canvasRef.current;
    if (!el || pages.length === 0) return;
    const onScroll = () => {
      const mid = el.scrollTop + el.clientHeight * 0.35;
      let found = 1;
      for (let i = 0; i < pageRefs.current.length; i++) {
        const node = pageRefs.current[i];
        if (node && node.offsetTop <= mid) found = i + 1;
      }
      setActivePage(found);
      setPageInput(String(found));
    };
    el.addEventListener('scroll', onScroll, { passive: true });
    return () => el.removeEventListener('scroll', onScroll);
  }, [pages.length]);

  // Close menus on outside click or Escape
  useEffect(() => {
    if (!exportOpen && !zoomMenuOpen && !viewMenuOpen) return;
    const onDown = (e) => {
      if (exportOpen && exportRef.current && !exportRef.current.contains(e.target)) setExportOpen(false);
      if (zoomMenuOpen && zoomRef.current && !zoomRef.current.contains(e.target)) setZoomMenuOpen(false);
      if (viewMenuOpen && viewMenuRef.current && !viewMenuRef.current.contains(e.target)) setViewMenuOpen(false);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') {
        setExportOpen(false);
        setZoomMenuOpen(false);
        setViewMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [exportOpen, zoomMenuOpen, viewMenuOpen]);

  // Highlight Find matches
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const marks = Array.from(canvas.querySelectorAll('.trulin-dv-mark'));
    marks.forEach((m) => m.classList.remove('is-active-mark'));
    setMatchCount(marks.length);
    if (marks.length === 0) {
      setActiveMatchIdx(0);
      return;
    }
    const clamped = Math.max(0, Math.min(marks.length - 1, activeMatchIdx));
    if (clamped !== activeMatchIdx) setActiveMatchIdx(clamped);
    const activeEl = marks[clamped];
    if (activeEl) {
      activeEl.classList.add('is-active-mark');
      activeEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, [searchRegex, activeMatchIdx, pages.length]);

  const applyZoom = useCallback((nextZoom) => {
    const el = canvasRef.current;
    const ratio = el && el.scrollHeight > 0 ? el.scrollTop / el.scrollHeight : 0;
    setZoomMode(nextZoom);
    requestAnimationFrame(() => {
      if (el && ratio > 0) el.scrollTop = ratio * el.scrollHeight;
    });
  }, []);

  // Keyboard shortcuts (+, -, 0, Ctrl+F, Esc)
  useEffect(() => {
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f') {
        e.preventDefault();
        setFindOpen(true);
        setTimeout(() => findInputRef.current?.focus(), 0);
        return;
      }
      if (e.key === 'Escape' && findOpen) {
        setFindOpen(false);
        return;
      }
      const tag = document.activeElement?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || document.activeElement?.isContentEditable) return;
      const curPct = Math.round(scale * 100);
      if (e.key === '=' || e.key === '+') {
        e.preventDefault();
        applyZoom(Math.min(200, curPct + 10));
      } else if (e.key === '-') {
        e.preventDefault();
        applyZoom(Math.max(50, curPct - 10));
      } else if (e.key === '0') {
        e.preventDefault();
        applyZoom('fit');
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [scale, applyZoom, findOpen]);

  const structuredType = (structuredDoc?.document_type || docType || 'PDF').toUpperCase();
  const isShowingOriginalPdf = viewMode === 'original' && Boolean(fileHref) && Boolean(originalFileState.pdfBytes);
  const isShowingOriginalDocx = viewMode === 'original' && Boolean(fileHref) && Boolean(originalFileState.docxBytes);
  const isShowingOriginalImage = viewMode === 'original' && Boolean(fileHref) && originalFileState.mime.startsWith('image/');
  const totalPageCount = isShowingOriginalPdf
    ? (originalPdfPages.length || structuredDoc?.pages?.length || pages.length)
    : isShowingOriginalDocx
      ? (originalDocxPages.length || structuredDoc?.pages?.length || pages.length)
      : pages.length;

  useEffect(() => {
    let cancelled = false;
    setOriginalPdfPages([]);
    setOriginalDocxPages([]);
    if (!fileHref) {
      setOriginalFileState({ loading: false, mime: '', pdfBytes: null, docxBytes: null });
      return;
    }
    setOriginalFileState({ loading: true, mime: '', pdfBytes: null, docxBytes: null });
    (async () => {
      try {
        const res = await fetch(fileHref);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const mime = (res.headers.get('content-type') || '').toLowerCase();
        const disp = (res.headers.get('content-disposition') || '').toLowerCase();
        if (mime.includes('pdf')) {
          const buf = await res.arrayBuffer();
          if (!cancelled) {
            setOriginalFileState({ loading: false, mime, pdfBytes: new Uint8Array(buf), docxBytes: null });
          }
        } else if (mime.includes('wordprocessingml') || disp.includes('.docx')) {
          const buf = await res.arrayBuffer();
          if (!cancelled) {
            setOriginalFileState({ loading: false, mime, pdfBytes: null, docxBytes: new Uint8Array(buf) });
          }
        } else {
          if (!cancelled) {
            setOriginalFileState({ loading: false, mime, pdfBytes: null, docxBytes: null });
          }
        }
      } catch {
        if (!cancelled) {
          setOriginalFileState({ loading: false, mime: '', pdfBytes: null, docxBytes: null });
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [fileHref]);

  const handleViewerActivePageChange = useCallback((pNum) => {
    setActivePage(pNum);
    setPageInput(String(pNum));
    thumbRefs.current[pNum - 1]?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, []);
  const jumpToPage = (num) => {
    const maxPages = Math.max(1, totalPageCount);
    const target = Math.max(1, Math.min(maxPages, num));
    setActivePage(target);
    setPageInput(String(target));
    thumbRefs.current[target - 1]?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    if (isShowingOriginalPdf && originalPageRefs.current[target - 1]) {
      originalPageRefs.current[target - 1].scrollIntoView({ behavior: 'smooth', block: 'start' });
    } else if (isShowingOriginalDocx && originalDocxPageRefs.current[target - 1]) {
      originalDocxPageRefs.current[target - 1].scrollIntoView({ behavior: 'smooth', block: 'start' });
    } else {
      pageRefs.current[target - 1]?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  };

  const downloadText = (ext, mime, raw) => {
    const blob = new Blob([raw], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${safeTitle}.${ext}`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleCopyPlainText = async () => {
    try {
      await navigator.clipboard.writeText(stripMarkdown(content));
      setCopiedText(true);
      setTimeout(() => setCopiedText(false), 1800);
    } catch {
      // Clipboard unavailable
    }
  };

  const isSpreadsheet = ['XLSX', 'XLS', 'CSV', 'TSV'].includes(structuredType) && (structuredDoc?.tables?.length > 0);
  const isSlideDeck = ['PPTX', 'PPT'].includes(structuredType) && (structuredDoc?.structure?.some((b) => b.block_type === 'slide'));
  const isImageDoc = structuredType === 'IMAGE';

  const resetEditBlocksToCurrent = useCallback(() => {
    const baseBlocks = structuredDoc?.structure?.length
      ? structuredDoc.structure.map((b) => ({ ...b }))
      : parseBlocks(content, joinWrappedLines).map((b, i) => ({
          id: `blk_edit_${i + 1}`,
          block_type: b.type === 'heading' ? 'heading' : 'paragraph',
          text: b.text || b.content || '',
          heading_level: b.level || null,
        }));
    setEditBlocks(baseBlocks);
    setUndoStack([]);
    setRedoStack([]);
  }, [structuredDoc, content, joinWrappedLines]);

  // Sync working-copy editBlocks when structuredDoc or content changes
  useEffect(() => {
    resetEditBlocksToCurrent();
  }, [resetEditBlocksToCurrent]);

  const handleExitEditMode = () => {
    resetEditBlocksToCurrent();
    setSaveFeedback('');
    setViewMode('structured');
  };

  const updateEditBlockText = (idx, nextText) => {
    setUndoStack((u) => [...u.slice(-24), editBlocks]);
    setRedoStack([]);
    setEditBlocks((prev) => prev.map((b, i) => (i === idx ? { ...b, text: nextText } : b)));
  };

  const handleUndo = () => {
    if (undoStack.length === 0) return;
    const prev = undoStack[undoStack.length - 1];
    setUndoStack((u) => u.slice(0, -1));
    setRedoStack((r) => [...r, editBlocks]);
    setEditBlocks(prev);
  };

  const handleRedo = () => {
    if (redoStack.length === 0) return;
    const nxt = redoStack[redoStack.length - 1];
    setRedoStack((r) => r.slice(0, -1));
    setUndoStack((u) => [...u, editBlocks]);
    setEditBlocks(nxt);
  };

  const handleSaveWorkingCopy = async () => {
    if (!onSaveStructured) return;
    setSavingEdit(true);
    setSaveFeedback('');
    try {
      const basePayload = structuredDoc
        ? { ...structuredDoc, structure: editBlocks }
        : {
            schema_version: '2.0',
            document_type: structuredType,
            metadata: { title: title || 'Document', source_filename: title || 'document' },
            structure: editBlocks,
          };
      const res = await onSaveStructured(basePayload);
      setSaveFeedback(formatWorkingCopySaveFeedback(res));
      setTimeout(() => setSaveFeedback(''), 3200);
    } catch {
      setSaveFeedback('Save failed');
    } finally {
      setSavingEdit(false);
    }
  };

  const activeSearchRegex = searchRegex;

  const displayPct = Math.round(scale * 100);
  const hasClaims = Array.isArray(claims) && claims.length > 0;

  const startSidebarResize = useCallback((e) => {
    e.preventDefault();
    const startX = e.clientX;
    const startWidth = sidebarWidth;
    setIsResizingSidebar(true);
    const prevCursor = document.body.style.cursor;
    const prevUserSelect = document.body.style.userSelect;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';

    const onMouseMove = (moveEvent) => {
      const nextWidth = Math.min(280, Math.max(96, startWidth + (moveEvent.clientX - startX)));
      setSidebarWidth(nextWidth);
    };

    const onMouseUp = () => {
      setIsResizingSidebar(false);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevUserSelect;
      window.removeEventListener('mousemove', onMouseMove);
      window.removeEventListener('mouseup', onMouseUp);
    };

    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('mouseup', onMouseUp);
  }, [sidebarWidth]);

  return (
    <div className="trulin-doc-reader" data-testid="document-preview">
      {/* Top Document Viewer Header (shown in Document Workspace view) */}
      {showHeader && (
        <div className="trulin-dv-header">
          <div className="trulin-dv-header-left">
            <span className="trulin-dv-brand-badge" aria-hidden="true">T</span>
            <span className="trulin-dv-header-brand">Document Viewer</span>
            <span className="trulin-dv-header-sep" aria-hidden="true">|</span>
            <span className="trulin-dv-header-title" title={title}>{title || 'Untitled Document'}</span>
            {docType && <span className="trulin-dv-type-pill">{String(docType).toUpperCase()}</span>}
          </div>
          <div className="trulin-dv-header-right">
            <div
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                background: '#F1F5F9',
                borderRadius: '7px',
                padding: '2px',
                gap: '2px',
              }}
              role="group"
              aria-label="Document view mode"
            >
              <button
                type="button"
                onClick={() => setViewMode('structured')}
                style={{
                  padding: '3px 9px',
                  fontSize: '0.72rem',
                  fontWeight: viewMode === 'structured' ? 700 : 600,
                  borderRadius: '5px',
                  border: 'none',
                  cursor: 'pointer',
                  background: viewMode === 'structured' ? '#FFFFFF' : 'transparent',
                  color: viewMode === 'structured' ? '#0F172A' : '#64748B',
                  boxShadow: viewMode === 'structured' ? '0 1px 2px rgba(15,23,42,0.08)' : 'none',
                }}
              >
                Structured
              </button>
              {fileHref && (
                <button
                  type="button"
                  onClick={() => setViewMode('original')}
                  style={{
                    padding: '3px 9px',
                    fontSize: '0.72rem',
                    fontWeight: viewMode === 'original' ? 700 : 600,
                    borderRadius: '5px',
                    border: 'none',
                    cursor: 'pointer',
                    background: viewMode === 'original' ? '#FFFFFF' : 'transparent',
                    color: viewMode === 'original' ? '#0F172A' : '#64748B',
                    boxShadow: viewMode === 'original' ? '0 1px 2px rgba(15,23,42,0.08)' : 'none',
                  }}
                >
                  Original
                </button>
              )}
              {onSaveStructured && (
                <button
                  type="button"
                  onClick={() => setViewMode('edit')}
                  style={{
                    padding: '3px 9px',
                    fontSize: '0.72rem',
                    fontWeight: viewMode === 'edit' ? 700 : 600,
                    borderRadius: '5px',
                    border: 'none',
                    cursor: 'pointer',
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: '4px',
                    background: viewMode === 'edit' ? '#FFFFFF' : 'transparent',
                    color: viewMode === 'edit' ? '#C2410C' : '#64748B',
                    boxShadow: viewMode === 'edit' ? '0 1px 2px rgba(15,23,42,0.08)' : 'none',
                  }}
                >
                  <Edit3 size={11} />
                  <span>Edit</span>
                </button>
              )}
            </div>

            <span className="trulin-dv-status-pill">
              <CheckCircle2 size={13} />
              <span>{statusLabel}</span>
            </span>
            {versionLabel && (
              <span className="trulin-dv-version-pill">
                <Info size={13} />
                <span>{versionLabel}</span>
              </span>
            )}
            {onClose && (
              <button
                type="button"
                className="trulin-dv-close-btn"
                title="Close document viewer"
                aria-label="Close document viewer"
                onClick={onClose}
              >
                <X size={16} />
              </button>
            )}
          </div>
        </div>
      )}

      {/* Main Workspace: Format-Aware Viewers, Annotated Overlay (pdf.js), Print Layout, Edit Mode, or Original/Structured Canvas */}
      {viewMode === 'overlay' && fileHref ? (
        <div className="trulin-dv-body" style={{ flexDirection: 'column', background: '#525659' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '6px 14px', background: '#FFFFFF', borderBottom: '1px solid #E2E8F0', fontSize: '0.75rem' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={{ fontWeight: 700, color: '#0F172A' }}>
                {viewMode === 'overlay' ? 'Annotated View' : 'Original Document'}
              </span>
              {selectedBlockId && (
                <span style={{ fontSize: '0.68rem', color: '#C2410C', background: '#FFF7ED', padding: '2px 8px', borderRadius: '999px', fontWeight: 600 }}>
                  Selected: {selectedBlockId}
                </span>
              )}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <button type="button" className="trulin-dv-pill-icon-btn" onClick={() => setViewMode('structured')} style={{ width: 'auto', padding: '0 8px', fontSize: '0.72rem', fontWeight: 600, border: '1px solid #CBD5E1' }}>Parsed View</button>
              {structuredDoc?.pages?.length > 0 && (
                <button type="button" className="trulin-dv-pill-icon-btn" onClick={() => setViewMode('faithful')} style={{ width: 'auto', padding: '0 8px', fontSize: '0.72rem', fontWeight: 600, border: '1px solid #CBD5E1' }}>Print Layout</button>
              )}
              <button type="button" className="trulin-dv-pill-icon-btn" onClick={() => setViewMode(viewMode === 'overlay' ? 'original' : 'overlay')} style={{ width: 'auto', padding: '0 8px', fontSize: '0.72rem', fontWeight: 600, border: '1px solid #FDBA74', background: viewMode === 'overlay' ? '#FFF7ED' : '#FFFFFF', color: '#C2410C' }}>
                {viewMode === 'overlay' ? 'Original Document' : 'Annotated View'}
              </button>
            </div>
          </div>
          {viewMode === 'original' && isImageDoc ? (
            <div style={{ flex: 1, minHeight: 0, overflow: 'auto', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '24px' }}>
              <img
                src={fileHref}
                alt={title || 'Original Image'}
                style={{ maxWidth: '100%', maxHeight: '100%', transform: `scale(${scale})`, transformOrigin: 'center', boxShadow: '0 4px 16px rgba(15,23,42,0.25)', background: '#FFFFFF' }}
              />
            </div>
          ) : viewMode === 'original' && structuredType !== 'PDF' ? (
            <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', padding: '32px', background: '#F7F5F0', gap: '14px', textAlign: 'center' }}>
              <div style={{ background: '#FFFFFF', border: '1px solid #E2E8F0', borderRadius: '10px', padding: '28px 36px', maxWidth: '460px', boxShadow: '0 4px 14px rgba(15,23,42,0.06)' }}>
                <div style={{ fontSize: '0.72rem', fontWeight: 700, color: '#EA580C', textTransform: 'uppercase', letterSpacing: '0.06em', marginBottom: '6px' }}>
                  Original {structuredType} Source File
                </div>
                <div style={{ fontSize: '0.96rem', fontWeight: 700, color: '#0F172A', marginBottom: '8px', wordBreak: 'break-word' }}>
                  {title || 'Document'}
                </div>
                <p style={{ fontSize: '0.78rem', color: '#64748B', margin: '0 0 18px', lineHeight: 1.5 }}>
                  This original {structuredType} binary is preserved on disk. Download the source file directly or switch to Parsed View to inspect its extracted structure.
                </p>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '10px' }}>
                  <a
                    href={fileHref}
                    download
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: '6px',
                      padding: '8px 16px',
                      borderRadius: '6px',
                      background: 'linear-gradient(135deg, #F97316 0%, #EA580C 100%)',
                      color: '#FFFFFF',
                      fontSize: '0.78rem',
                      fontWeight: 700,
                      textDecoration: 'none',
                    }}
                  >
                    <Download size={14} />
                    <span>Download Original {structuredType}</span>
                  </a>
                  <button
                    type="button"
                    onClick={() => setViewMode('structured')}
                    style={{
                      padding: '8px 14px',
                      borderRadius: '6px',
                      border: '1px solid #CBD5E1',
                      background: '#FFFFFF',
                      color: '#0F172A',
                      fontSize: '0.78rem',
                      fontWeight: 600,
                      cursor: 'pointer',
                    }}
                  >
                    Back to Parsed View
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <Suspense fallback={<div style={{ padding: '24px', color: '#64748B', fontSize: '0.85rem' }}>Loading PDF viewer…</div>}>
              <PdfOverlayViewer
                fileHref={fileHref}
                structuredDoc={structuredDoc}
                claims={claims}
                zoomPct={displayPct}
                showOverlay={viewMode === 'overlay'}
                selectedBlockId={selectedBlockId}
                onSelectBlock={(bid) => setSelectedBlockId(bid)}
              />
            </Suspense>
          )}
        </div>
      ) : viewMode === 'faithful' && structuredDoc ? (
        <div className="trulin-dv-body" style={{ flexDirection: 'column', background: '#F7F5F0' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '6px 14px', background: '#FFFFFF', borderBottom: '1px solid #E2E8F0', fontSize: '0.75rem' }}>
            <span style={{ fontWeight: 700, color: '#0F172A' }}>Print Layout</span>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <button type="button" className="trulin-dv-pill-icon-btn" onClick={() => setViewMode('structured')} style={{ width: 'auto', padding: '0 8px', fontSize: '0.72rem', fontWeight: 600, border: '1px solid #CBD5E1' }}>Parsed View</button>
              {fileHref && (
                <button type="button" className="trulin-dv-pill-icon-btn" onClick={() => setViewMode('overlay')} style={{ width: 'auto', padding: '0 8px', fontSize: '0.72rem', fontWeight: 600, border: '1px solid #CBD5E1' }}>Annotated View</button>
              )}
            </div>
          </div>
          <FaithfulHtmlViewer
            structuredDoc={structuredDoc}
            zoomPct={displayPct}
            selectedBlockId={selectedBlockId}
            onSelectBlock={(bid) => setSelectedBlockId(bid)}
          />
        </div>
      ) : viewMode === 'edit' ? (
        <div className="trulin-dv-body" style={{ flexDirection: 'column', background: '#F7F5F0' }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              padding: '8px 18px',
              background: '#FFFFFF',
              borderBottom: '1px solid #E2E8F0',
              gap: '10px',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={{ fontSize: '0.76rem', fontWeight: 700, color: '#0F172A' }}>
                Working-Copy Block Editor
              </span>
              <span style={{ fontSize: '0.70rem', color: '#64748B' }}>
                (Original uploaded file is preserved untouched)
              </span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <button
                type="button"
                disabled={undoStack.length === 0}
                onClick={handleUndo}
                className="trulin-dv-pill-icon-btn"
                title="Undo"
                aria-label="Undo"
                style={{ border: '1px solid #CBD5E1', width: 'auto', padding: '0 8px', gap: '4px', fontSize: '0.73rem', fontWeight: 600 }}
              >
                <Undo2 size={13} /> Undo
              </button>
              <button
                type="button"
                disabled={redoStack.length === 0}
                onClick={handleRedo}
                className="trulin-dv-pill-icon-btn"
                title="Redo"
                aria-label="Redo"
                style={{ border: '1px solid #CBD5E1', width: 'auto', padding: '0 8px', gap: '4px', fontSize: '0.73rem', fontWeight: 600 }}
              >
                <Redo2 size={13} /> Redo
              </button>
              {saveFeedback && (
                <span style={{ fontSize: '0.72rem', fontWeight: 700, color: saveFeedback === 'Save failed' ? '#DC2626' : '#15803D' }}>{saveFeedback}</span>
              )}
              <button
                type="button"
                disabled={savingEdit}
                onClick={handleExitEditMode}
                className="trulin-dv-pill-icon-btn"
                title="Exit editor without saving changes"
                aria-label="Exit editor"
                style={{
                  border: '1px solid #CBD5E1',
                  width: 'auto',
                  padding: '0 10px',
                  gap: '4px',
                  fontSize: '0.73rem',
                  fontWeight: 600,
                  color: '#475569',
                }}
              >
                <X size={13} /> Exit
              </button>
              <button
                type="button"
                disabled={savingEdit}
                onClick={handleSaveWorkingCopy}
                style={{
                  padding: '5px 12px',
                  fontSize: '0.75rem',
                  fontWeight: 700,
                  borderRadius: '6px',
                  border: 'none',
                  background: 'linear-gradient(135deg, #F97316 0%, #EA580C 100%)',
                  color: '#FFFFFF',
                  cursor: savingEdit ? 'wait' : 'pointer',
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '5px',
                }}
              >
                <Save size={13} />
                <span>{savingEdit ? 'Saving...' : 'Save Working Copy'}</span>
              </button>
            </div>
          </div>
          <div style={{ flex: 1, overflowY: 'auto', padding: '20px', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '10px' }}>
            <div style={{ width: '100%', maxWidth: '760px', background: '#FFFFFF', border: '1px solid #E2E8F0', borderRadius: '6px', padding: '24px 28px', display: 'flex', flexDirection: 'column', gap: '12px' }}>
              {editBlocks.map((blk, idx) => (
                <div key={blk.id || idx} style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                  <span style={{ fontSize: '0.66rem', fontWeight: 700, color: '#EA580C', textTransform: 'uppercase' }}>
                    {blk.block_type === 'heading' ? `Heading ${blk.heading_level || 2}` : blk.block_type}
                  </span>
                  <textarea
                    value={blk.text || ''}
                    rows={blk.block_type === 'heading' ? 1 : Math.min(6, Math.max(2, Math.ceil((blk.text || '').length / 90)))}
                    onChange={(e) => updateEditBlockText(idx, e.target.value)}
                    style={{
                      width: '100%',
                      boxSizing: 'border-box',
                      padding: '8px 10px',
                      fontSize: blk.block_type === 'heading' ? '0.92rem' : '0.80rem',
                      fontWeight: blk.block_type === 'heading' ? 700 : 400,
                      fontFamily: 'inherit',
                      color: '#0F172A',
                      background: '#F8FAFC',
                      border: '1px solid #CBD5E1',
                      borderRadius: '6px',
                      resize: 'vertical',
                    }}
                  />
                </div>
              ))}
            </div>
          </div>
        </div>
      ) : isSpreadsheet ? (
        <div className="trulin-dv-body">
          <SpreadsheetViewer structuredDoc={structuredDoc} />
        </div>
      ) : isSlideDeck ? (
        <div className="trulin-dv-body">
          <SlideDeckViewer structuredDoc={structuredDoc} />
        </div>
      ) : isImageDoc ? (
        <div className="trulin-dv-body">
          <ImageOcrViewer title={title} fileHref={fileHref} structuredDoc={structuredDoc} />
        </div>
      ) : (
      <div className="trulin-dv-body">
        {!loading && pages.length > 0 && sidebarOpen && (
          <>
            <aside
              className="trulin-dv-sidebar"
              aria-label="Document navigation"
              style={{ width: `${sidebarWidth}px` }}
            >
              <div className="trulin-dv-tabs" role="tablist">
                <button
                  type="button"
                  role="tab"
                  aria-selected={true}
                  className="trulin-dv-tab is-active"
                >
                  Thumbnails
                </button>
              </div>

              <div className="trulin-dv-rail" aria-label="Page thumbnails">
                {viewMode === 'original' && fileHref && (originalFileState.loading || (isShowingOriginalPdf && originalPdfPages.length === 0) || (isShowingOriginalDocx && originalDocxPages.length === 0)) ? (
                  [1, 2, 3].map((sk) => (
                    <div key={`thumb-skel-${sk}`} className="trulin-dv-thumb-btn" style={{ cursor: 'default' }}>
                      <div className="trulin-dv-thumb-sheet" style={{ padding: '8px', display: 'flex', flexDirection: 'column', gap: '5px' }}>
                        <div style={{ height: '6px', width: '70%', background: '#E2E8F0', borderRadius: '2px' }} />
                        <div style={{ height: '4px', width: '92%', background: '#F1F5F9', borderRadius: '2px' }} />
                        <div style={{ height: '4px', width: '85%', background: '#F1F5F9', borderRadius: '2px' }} />
                        <div style={{ height: '4px', width: '60%', background: '#F1F5F9', borderRadius: '2px' }} />
                      </div>
                      <span className="trulin-dv-thumb-num">{sk}</span>
                    </div>
                  ))
                ) : isShowingOriginalPdf && originalPdfPages.length > 0
                  ? originalPdfPages.map((pg, idx) => {
                      const pNum = idx + 1;
                      const isActive = activePage === pNum;
                      return (
                        <button
                          key={`thumb-orig-${pNum}`}
                          ref={(el) => { thumbRefs.current[idx] = el; }}
                          type="button"
                          className={`trulin-dv-thumb-btn ${isActive ? 'is-active' : ''}`}
                          onClick={() => jumpToPage(pNum)}
                        >
                          <div className="trulin-dv-thumb-sheet" style={{ overflow: 'hidden', padding: 0 }}>
                            <Suspense fallback={null}>
                              <PdfThumbnail pageProxy={pg} width={84} />
                            </Suspense>
                          </div>
                          <span className={`trulin-dv-thumb-num ${isActive ? 'is-active-badge' : ''}`}>
                            {pNum}
                          </span>
                        </button>
                      );
                    })
                  : isShowingOriginalDocx && originalDocxPages.length > 0
                    ? originalDocxPages.map((pgEl, idx) => {
                        const pNum = idx + 1;
                        const isActive = activePage === pNum;
                        return (
                          <button
                            key={`thumb-docx-${pNum}`}
                            ref={(el) => { thumbRefs.current[idx] = el; }}
                            type="button"
                            className={`trulin-dv-thumb-btn ${isActive ? 'is-active' : ''}`}
                            onClick={() => jumpToPage(pNum)}
                          >
                            <div className="trulin-dv-thumb-sheet" style={{ overflow: 'hidden', padding: 0 }}>
                              <Suspense fallback={null}>
                                <DocxThumbnail pageEl={pgEl} width={84} />
                              </Suspense>
                            </div>
                            <span className={`trulin-dv-thumb-num ${isActive ? 'is-active-badge' : ''}`}>
                              {pNum}
                            </span>
                          </button>
                        );
                      })
                  : pages.map((pageBlocks, idx) => {
                  const pNum = idx + 1;
                  const isActive = activePage === pNum;
                  return (
                    <button
                      key={`thumb-${pNum}`}
                      type="button"
                      className={`trulin-dv-thumb-btn ${isActive ? 'is-active' : ''}`}
                      onClick={() => jumpToPage(pNum)}
                    >
                      <div className="trulin-dv-thumb-sheet">
                        <div className="trulin-dv-thumb-mini">
                          {idx === 0 && pageBlocks[0]?.type !== 'heading' && <h1>{title}</h1>}
                          {pageBlocks.slice(0, 8).map((b, bi) => {
                            if (b.type === 'heading') return <h2 key={bi}>{b.text}</h2>;
                            if (b.type === 'paragraph') return <p key={bi}>{b.text}</p>;
                            if (b.type === 'list') return <p key={bi}>{b.items.slice(0, 3).join(' • ')}</p>;
                            if (b.type === 'table') return <p key={bi}>{b.headers.join(' | ')}</p>;
                            return null;
                          })}
                        </div>
                      </div>
                      <span className={`trulin-dv-thumb-num ${isActive ? 'is-active-badge' : ''}`}>
                        {pNum}
                      </span>
                    </button>
                  );
                })}
              </div>
            </aside>
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="Resize thumbnails sidebar"
              title="Drag to resize thumbnails"
              className={`trulin-dv-resizer ${isResizingSidebar ? 'is-resizing' : ''}`}
              onMouseDown={startSidebarResize}
            />
          </>
        )}

        <div className="trulin-dv-stage">
          {/* Top-left floating bar: Sidebar Collapse + Floating Pill Toolbar */}
          {!loading && pages.length > 0 && (
            <div className="trulin-dv-floating-bar">
              <button
                type="button"
                className="trulin-dv-collapse-btn"
                title={sidebarOpen ? 'Collapse sidebar' : 'Expand sidebar'}
                aria-label={sidebarOpen ? 'Collapse sidebar' : 'Expand sidebar'}
                onClick={() => setSidebarOpen((v) => !v)}
              >
                {sidebarOpen ? <ChevronsLeft size={15} /> : <ChevronsRight size={15} />}
              </button>

              <div className="trulin-dv-pill-toolbar">
                <span className="trulin-dv-pill-label">Page</span>
                <input
                  type="text"
                  aria-label="Current page number"
                  className="trulin-dv-page-input"
                  value={pageInput}
                  onChange={(e) => setPageInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      const n = parseInt(pageInput, 10);
                      if (!Number.isNaN(n)) jumpToPage(n);
                    }
                  }}
                  onBlur={() => {
                    const n = parseInt(pageInput, 10);
                    if (!Number.isNaN(n)) jumpToPage(n);
                    else setPageInput(String(activePage));
                  }}
                />
                <span className="trulin-dv-pill-label">/ {totalPageCount}</span>

                <span className="trulin-dv-pill-sep" aria-hidden="true" />

                <button
                  type="button"
                  aria-label="Zoom out"
                  title="Zoom out (-)"
                  className="trulin-dv-pill-icon-btn"
                  disabled={displayPct <= 50}
                  onClick={() => applyZoom(Math.max(50, displayPct - 10))}
                >
                  <Minus size={14} />
                </button>

                <div ref={zoomRef} style={{ position: 'relative' }}>
                  <button
                    type="button"
                    className="trulin-dv-zoom-trigger"
                    aria-expanded={zoomMenuOpen}
                    aria-label="Zoom percentage options"
                    onClick={() => setZoomMenuOpen((o) => !o)}
                  >
                    <span>{zoomMode === 'fit' ? `Fit (${displayPct}%)` : `${displayPct}%`}</span>
                    <ChevronDown size={13} />
                  </button>
                  {zoomMenuOpen && (
                    <div className="trulin-dv-zoom-menu" role="menu">
                      <button
                        type="button"
                        className={`trulin-dv-zoom-option ${zoomMode === 'fit' ? 'is-selected' : ''}`}
                        onClick={() => {
                          applyZoom('fit');
                          setZoomMenuOpen(false);
                        }}
                      >
                        <span>Fit</span>
                        {zoomMode === 'fit' && <Check size={12} />}
                      </button>
                      {ZOOM_PRESETS.map((pct) => (
                        <button
                          key={pct}
                          type="button"
                          className={`trulin-dv-zoom-option ${zoomMode === pct ? 'is-selected' : ''}`}
                          onClick={() => {
                            applyZoom(pct);
                            setZoomMenuOpen(false);
                          }}
                        >
                          <span>{pct}%</span>
                          {zoomMode === pct && <Check size={12} />}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                <button
                  type="button"
                  aria-label="Zoom in"
                  title="Zoom in (+)"
                  className="trulin-dv-pill-icon-btn"
                  disabled={displayPct >= 200}
                  onClick={() => applyZoom(Math.min(200, displayPct + 10))}
                >
                  <Plus size={14} />
                </button>

                <span className="trulin-dv-pill-sep" aria-hidden="true" />

                <button
                  type="button"
                  className={`trulin-dv-pill-icon-btn ${findOpen ? 'is-active' : ''}`}
                  title="Find in document (Ctrl+F)"
                  aria-label="Find in document"
                  aria-pressed={findOpen}
                  onClick={() => {
                    setFindOpen((prev) => {
                      const next = !prev;
                      if (next) setTimeout(() => findInputRef.current?.focus(), 0);
                      return next;
                    });
                  }}
                >
                  <Search size={14} />
                </button>

                {!showHeader && onSaveStructured && (
                  <button
                    type="button"
                    data-testid="document-edit-trigger"
                    className="trulin-dv-pill-icon-btn"
                    title="Edit working copy"
                    aria-label="Edit"
                    onClick={() => setViewMode('edit')}
                    style={{
                      width: 'auto',
                      padding: '0 8px',
                      gap: '4px',
                      fontSize: '0.72rem',
                      fontWeight: 600,
                      color: '#C2410C',
                      border: '1px solid #FDBA74',
                      background: '#FFF7ED',
                    }}
                  >
                    <Edit3 size={12} />
                    <span>Edit</span>
                  </button>
                )}

                <div ref={exportRef} style={{ position: 'relative' }}>
                  <button
                    type="button"
                    data-testid="document-export-trigger"
                    className="trulin-dv-export-trigger"
                    aria-expanded={exportOpen}
                    onClick={() => setExportOpen((o) => !o)}
                  >
                    <Download size={14} />
                    <span>Export</span>
                    <ChevronDown size={13} />
                  </button>

                  {exportOpen && (
                    <div className="trulin-dv-export-card" role="menu">
                      <div className="trulin-dv-export-section-label">DOCUMENT</div>
                      {fileHref && (
                        <>
                          <a
                            href={fileHref}
                            download={isShowingOriginalDocx ? `${safeTitle}.docx` : true}
                            className="trulin-dv-export-row"
                            onClick={() => setExportOpen(false)}
                          >
                            <Download size={15} className="trulin-dv-export-row-icon" />
                            <div className="trulin-dv-export-row-copy">
                              <span className="trulin-dv-export-row-title">
                                {isShowingOriginalDocx ? 'Download Original Word (.docx)' : 'Download Original File'}
                              </span>
                              <span className="trulin-dv-export-row-sub">Original uploaded document</span>
                            </div>
                          </a>
                          <a
                            href={fileHref.replace(/\/file(?:\?.*)?$/, '/export?format=docx')}
                            download={`${safeTitle}.docx`}
                            className="trulin-dv-export-row"
                            onClick={() => setExportOpen(false)}
                          >
                            <FileText size={15} className="trulin-dv-export-row-icon" />
                            <div className="trulin-dv-export-row-copy">
                              <span className="trulin-dv-export-row-title">Export Word (.docx)</span>
                              <span className="trulin-dv-export-row-sub">Reconstructed Word document</span>
                            </div>
                          </a>
                        </>
                      )}
                      {content && (
                        <button
                          type="button"
                          className="trulin-dv-export-row"
                          onClick={() => {
                            downloadText('txt', 'text/plain;charset=utf-8', stripMarkdown(content));
                            setExportOpen(false);
                          }}
                        >
                          <FileText size={15} className="trulin-dv-export-row-icon" />
                          <div className="trulin-dv-export-row-copy">
                            <span className="trulin-dv-export-row-title">Export Plain Text</span>
                            <span className="trulin-dv-export-row-sub">Extracted text content</span>
                          </div>
                        </button>
                      )}

                      {(hasClaims || content) && (
                        <>
                          <div className="trulin-dv-export-divider" />
                          <div className="trulin-dv-export-section-label">EXTRACTED DATA</div>
                        </>
                      )}

                      {hasClaims && (
                        <>
                          <button
                            type="button"
                            className="trulin-dv-export-row"
                            onClick={() => {
                              downloadText('claims.json', 'application/json;charset=utf-8', JSON.stringify(claims, null, 2));
                              setExportOpen(false);
                            }}
                          >
                            <Braces size={15} className="trulin-dv-export-row-icon" />
                            <div className="trulin-dv-export-row-copy">
                              <span className="trulin-dv-export-row-title">Export Claims (.json)</span>
                              <span className="trulin-dv-export-row-sub">Claims in JSON format</span>
                            </div>
                          </button>
                          <button
                            type="button"
                            className="trulin-dv-export-row"
                            onClick={() => {
                              downloadText('claims.csv', 'text/csv;charset=utf-8', claimsToCsv(claims));
                              setExportOpen(false);
                            }}
                          >
                            <Table2 size={15} className="trulin-dv-export-row-icon" />
                            <div className="trulin-dv-export-row-copy">
                              <span className="trulin-dv-export-row-title">Export Claims (.csv)</span>
                              <span className="trulin-dv-export-row-sub">Claims in CSV format</span>
                            </div>
                          </button>
                        </>
                      )}

                      {content && (
                        <button
                          type="button"
                          className="trulin-dv-export-row"
                          onClick={() => {
                            handleCopyPlainText();
                            setExportOpen(false);
                          }}
                        >
                          {copiedText ? (
                            <Check size={15} className="trulin-dv-export-row-icon" style={{ color: '#16A34A' }} />
                          ) : (
                            <Copy size={15} className="trulin-dv-export-row-icon" />
                          )}
                          <div className="trulin-dv-export-row-copy">
                            <span className="trulin-dv-export-row-title">
                              {copiedText ? 'Copied Plain Text' : 'Copy Plain Text'}
                            </span>
                            <span className="trulin-dv-export-row-sub">Copy document text</span>
                          </div>
                        </button>
                      )}
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* Floating Find Bar */}
          {findOpen && pages.length > 0 && (
            <div className="trulin-dv-findbar" role="search" aria-label="Find in document">
              <Search size={14} className="trulin-dv-find-icon" />
              <input
                ref={findInputRef}
                type="text"
                className="trulin-dv-find-input"
                placeholder="Find in document..."
                value={findQuery}
                onChange={(e) => {
                  setFindQuery(e.target.value);
                  setActiveMatchIdx(0);
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && matchCount > 0) {
                    e.preventDefault();
                    setActiveMatchIdx((idx) =>
                      e.shiftKey ? (idx - 1 + matchCount) % matchCount : (idx + 1) % matchCount
                    );
                  } else if (e.key === 'Escape') {
                    setFindOpen(false);
                  }
                }}
              />
              <span className="trulin-dv-find-count">
                {findQuery.trim() ? `${matchCount > 0 ? activeMatchIdx + 1 : 0} of ${matchCount}` : '0 of 0'}
              </span>
              <button
                type="button"
                className="trulin-dv-pill-icon-btn"
                aria-label="Previous match"
                disabled={matchCount === 0}
                onClick={() => setActiveMatchIdx((idx) => (idx - 1 + matchCount) % matchCount)}
              >
                <ChevronLeft size={14} />
              </button>
              <button
                type="button"
                className="trulin-dv-pill-icon-btn"
                aria-label="Next match"
                disabled={matchCount === 0}
                onClick={() => setActiveMatchIdx((idx) => (idx + 1) % matchCount)}
              >
                <ChevronRight size={14} />
              </button>
              <button
                type="button"
                className="trulin-dv-pill-icon-btn"
                aria-label="Close find bar"
                onClick={() => setFindOpen(false)}
              >
                <X size={14} />
              </button>
            </div>
          )}

          <div ref={canvasRef} className="trulin-dv-canvas">
            {viewMode === 'original' && fileHref && originalFileState.loading ? (
              <div className="trulin-dv-sheet" style={{ gap: '12px' }}>
                <div>
                  <div style={{ height: '18px', width: '55%', background: '#E2E8F0', borderRadius: '4px', marginBottom: '16px' }} />
                  <div style={{ height: '10px', width: '92%', background: '#F1F5F9', borderRadius: '4px', marginBottom: '10px' }} />
                  <div style={{ height: '10px', width: '88%', background: '#F1F5F9', borderRadius: '4px', marginBottom: '10px' }} />
                  <div style={{ height: '10px', width: '76%', background: '#F1F5F9', borderRadius: '4px' }} />
                </div>
              </div>
            ) : isShowingOriginalPdf ? (
              <div style={{ width: '100%', flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
                <Suspense fallback={<div style={{ padding: '24px', color: '#64748B', fontSize: '0.85rem' }}>Loading PDF viewer…</div>}>
                  <PdfOverlayViewer
                    fileHref={fileHref}
                    pdfData={originalFileState.pdfBytes}
                    structuredDoc={structuredDoc}
                    claims={claims}
                    zoomPct={displayPct}
                    showOverlay={false}
                    selectedBlockId={selectedBlockId}
                    onSelectBlock={(bid) => setSelectedBlockId(bid)}
                    onPagesLoaded={setOriginalPdfPages}
                    onActivePageChange={handleViewerActivePageChange}
                    pageRefs={originalPageRefs}
                    background="#F7F5F0"
                  />
                </Suspense>
              </div>
            ) : isShowingOriginalDocx ? (
              <div style={{ width: '100%', flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
                <Suspense fallback={<div style={{ padding: '24px', color: '#64748B', fontSize: '0.85rem' }}>Loading DOCX viewer…</div>}>
                  <DocxRawViewer
                    docxData={originalFileState.docxBytes}
                    zoomPct={displayPct}
                    onPagesLoaded={setOriginalDocxPages}
                    onActivePageChange={handleViewerActivePageChange}
                    pageRefs={originalDocxPageRefs}
                  />
                </Suspense>
              </div>
            ) : isShowingOriginalImage ? (
              <div style={{ width: '100%', flex: 1, minHeight: 0, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '24px' }}>
                <img
                  src={fileHref}
                  alt={title || 'Original Image'}
                  style={{ maxWidth: '100%', maxHeight: '100%', transform: `scale(${scale})`, transformOrigin: 'center', boxShadow: '0 4px 16px rgba(15,23,42,0.18)', background: '#FFFFFF' }}
                />
              </div>
            ) : loading ? (
              <div className="trulin-dv-sheet" style={{ gap: '12px' }}>
                <div>
                  <div style={{ height: '18px', width: '55%', background: '#E2E8F0', borderRadius: '4px', marginBottom: '16px' }} />
                  <div style={{ height: '10px', width: '92%', background: '#F1F5F9', borderRadius: '4px', marginBottom: '10px' }} />
                  <div style={{ height: '10px', width: '88%', background: '#F1F5F9', borderRadius: '4px', marginBottom: '10px' }} />
                  <div style={{ height: '10px', width: '76%', background: '#F1F5F9', borderRadius: '4px' }} />
                </div>
              </div>
            ) : pages.length === 0 ? (
              <div style={{ padding: '44px 24px', textAlign: 'center', color: '#64748B', background: '#FFFFFF', borderRadius: '8px', border: '1px solid #E2E8F0', maxWidth: '460px', width: '100%', marginTop: '40px' }}>
                <FileText size={26} color="#94A3B8" style={{ margin: '0 auto 8px auto', display: 'block' }} />
                <div style={{ fontWeight: 700, color: '#0F172A', marginBottom: '4px' }}>No readable content</div>
                <div style={{ fontSize: '0.78rem' }}>Use Export to download the original file if available.</div>
              </div>
            ) : (
              pages.map((pageBlocks, pageIdx) => (
                <div
                  key={`page-${pageIdx}`}
                  ref={(el) => { pageRefs.current[pageIdx] = el; }}
                  className="trulin-dv-page-wrap"
                  style={{
                    width: `${Math.round(BASE_PAGE_WIDTH * scale)}px`,
                    height: `${Math.round(BASE_PAGE_HEIGHT * scale)}px`,
                  }}
                >
                  <div
                    className="trulin-dv-sheet"
                    style={{
                      transform: scale !== 1 ? `scale(${scale})` : 'none',
                    }}
                  >
                    <div className="trulin-dv-sheet-rule" aria-hidden="true" />
                    <div className="trulin-dv-sheet-body">
                      {pageIdx === 0 && pageBlocks[0]?.type !== 'heading' && (
                        <h1 className="trulin-dv-doc-title">{highlightText(title, activeSearchRegex)}</h1>
                      )}
                      {pageBlocks.map((b, bi) => {
                        const isSel = b.id && selectedBlockId === b.id;
                        if (b.type === 'heading') {
                          const Tag = b.level === 1 ? 'h1' : b.level === 2 ? 'h2' : 'h3';
                          return (
                            <Tag
                              key={bi}
                              onClick={() => b.id && setSelectedBlockId(b.id)}
                              style={isSel ? { backgroundColor: '#FFF7ED', outline: '1.5px solid #F97316', borderRadius: '3px', cursor: 'pointer' } : (b.id ? { cursor: 'pointer' } : undefined)}
                            >
                              {renderInline(b.text, activeSearchRegex)}
                            </Tag>
                          );
                        }
                        if (b.type === 'paragraph') {
                          return (
                            <p
                              key={bi}
                              onClick={() => b.id && setSelectedBlockId(b.id)}
                              style={{
                                ...(b.indentation ? { paddingLeft: `${b.indentation * 18}px` } : {}),
                                ...(b.isBold ? { fontWeight: 600 } : {}),
                                ...(isSel ? { backgroundColor: '#FFF7ED', outline: '1.5px solid #F97316', borderRadius: '3px' } : {}),
                                ...(b.id ? { cursor: 'pointer' } : {}),
                              }}
                            >
                              {renderInline(b.text, activeSearchRegex)}
                            </p>
                          );
                        }
                        if (b.type === 'blockquote') return <blockquote key={bi}>{renderInline(b.text, activeSearchRegex)}</blockquote>;
                        if (b.type === 'hr') return <hr key={bi} />;
                        if (b.type === 'code') return <pre key={bi}><code>{highlightText(b.content, activeSearchRegex)}</code></pre>;
                        if (b.type === 'list') {
                          const ListTag = b.ordered ? 'ol' : 'ul';
                          return (
                            <ListTag key={bi} start={b.ordered ? b.start : undefined}>
                              {b.items.map((item, ii) => <li key={ii}>{renderInline(item, activeSearchRegex)}</li>)}
                            </ListTag>
                          );
                        }
                        if (b.type === 'table') {
                          return (
                            <table key={bi}>
                              <thead>
                                <tr>
                                  {b.headers.map((h, hi) => (
                                    <th key={hi} style={{ textAlign: b.aligns[hi] || 'left' }}>{renderInline(h, activeSearchRegex)}</th>
                                  ))}
                                </tr>
                              </thead>
                              <tbody>
                                {b.rows.map((row, ri) => (
                                  <tr key={ri}>
                                    {row.map((cell, ci) => (
                                      <td key={ci} style={{ textAlign: b.aligns[ci] || 'left' }}>{renderInline(cell, activeSearchRegex)}</td>
                                    ))}
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          );
                        }
                        return null;
                      })}
                    </div>
                    <div className="trulin-dv-footer">
                      <span>© {title}</span>
                      <span>Page {pageIdx + 1} of {pages.length}</span>
                    </div>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      </div>
      )}
    </div>
  );
}
