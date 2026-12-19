function firstNonEmptyText(...values) {
  return values.find((value) => typeof value === 'string' && value.trim())?.trim() || '';
}

function pathsFromConflictRecords(conflicts) {
  return (Array.isArray(conflicts) ? conflicts : []).flatMap((conflict) => {
    if (!conflict || typeof conflict !== 'object') return [];

    const sourceA = firstNonEmptyText(conflict.source_a, conflict.claim_1_source, conflict.claim_a_source);
    const sourceB = firstNonEmptyText(conflict.source_b, conflict.claim_2_source, conflict.claim_b_source);
    const ruleA = firstNonEmptyText(conflict.claim_a_text, conflict.claim_1_text, conflict.claim_1_evidence);
    const ruleB = firstNonEmptyText(conflict.claim_b_text, conflict.claim_2_text, conflict.claim_2_evidence);

    return [
      ruleA && {
        path_label: `Path A${sourceA ? `: ${sourceA}` : ''}`,
        source_title: sourceA,
        section: firstNonEmptyText(conflict.claim_a_section, conflict.claim_1_section) || null,
        rule_summary: ruleA,
        verbatim_quote: firstNonEmptyText(conflict.claim_a_evidence, conflict.claim_1_evidence) || null,
        document_id: conflict.claim_a_document_id || conflict.claim_1_document_id || null,
        claim_id: conflict.claim_a_id || conflict.claim_1_id || null,
      },
      ruleB && {
        path_label: `Path B${sourceB ? `: ${sourceB}` : ''}`,
        source_title: sourceB,
        section: firstNonEmptyText(conflict.claim_b_section, conflict.claim_2_section) || null,
        rule_summary: ruleB,
        verbatim_quote: firstNonEmptyText(conflict.claim_b_evidence, conflict.claim_2_evidence) || null,
        document_id: conflict.claim_b_document_id || conflict.claim_2_document_id || null,
        claim_id: conflict.claim_b_id || conflict.claim_2_id || null,
      },
    ].filter(Boolean);
  });
}

export function resolveConflictPathways(conflictAnalysis, conflicts) {
  // Retrieval conflict records are the source of the two operative claim texts.
  // Prefer them when both sides are present so the UI never substitutes generic labels.
  const retrievedPathways = pathsFromConflictRecords(conflicts);
  if (retrievedPathways.length >= 2) return retrievedPathways;

  const structuredPathways = Array.isArray(conflictAnalysis?.pathways)
    ? conflictAnalysis.pathways.filter((pathway) => firstNonEmptyText(pathway?.rule_summary))
    : [];
  if (structuredPathways.length) return structuredPathways;

  return retrievedPathways;
}
