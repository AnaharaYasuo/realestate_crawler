/**
 * EstateScope Local Design System -> Figma Variables Sync Script (Issue #2547)
 *
 * Target Figma File: 5mz0A5nzt3RctsNkGUNYeJ (EstateScope x realestate_crawler Wireframes)
 * Target Collection: VariableCollectionId:4:2 ("Wireframe Tokens")
 * Base System:       Digital Agency Design System (DADS) v2.18.5 / @digital-go-jp/design-tokens@2.1.0
 *
 * How to run:
 *   1. Via Antigravity Figma MCP (`use_figma` on fileKey "5mz0A5nzt3RctsNkGUNYeJ"), OR
 *   2. Directly in Figma Desktop Dev Console / Quick Actions -> Run Plugin script.
 *
 * Idempotently updates all 21 existing Wireframe Tokens to DADS-compliant values
 * and creates the 18 additional local design system variables (brand, borders,
 * info semantic, immutable DADS focus ring, and link colors).
 */

async function syncEstateScopeDadsVariables() {
  const TARGET_COLLECTION_ID = "VariableCollectionId:4:2";
  const TARGET_COLLECTION_NAME = "Wireframe Tokens";

  const TOKENS = {
    // Neutral text & surface (DADS solid-gray)
    "text/primary": { type: "COLOR", value: "#1a1a1a" },
    "text/secondary": { type: "COLOR", value: "#4d4d4d" },
    "text/muted": { type: "COLOR", value: "#666666" },
    "text/inverse": { type: "COLOR", value: "#ffffff" },
    "bg/canvas": { type: "COLOR", value: "#f2f2f2" },
    "bg/surface": { type: "COLOR", value: "#ffffff" },
    "bg/muted": { type: "COLOR", value: "#f2f2f2" },
    "bg/subtle": { type: "COLOR", value: "#e6e6e6" },
    "bg/dark": { type: "COLOR", value: "#1a1a1a" },

    // Borders (>= 3.0:1 WCAG 2.2 AA non-text contrast)
    "border/default": { type: "COLOR", value: "#949494" },
    "border/canvas": { type: "COLOR", value: "#7f7f7f" },
    "border/strong": { type: "COLOR", value: "#4d4d4d" },

    // EstateScope local brand key color (DADS light-blue deep scale)
    "brand/primary": { type: "COLOR", value: "#00428c" },
    "brand/primary-hover": { type: "COLOR", value: "#00316a" },
    "brand/primary-active": { type: "COLOR", value: "#00234b" },
    "brand/secondary": { type: "COLOR", value: "#0055ad" },
    "brand/surface-subtle": { type: "COLOR", value: "#f0f9ff" },
    "brand/surface-muted": { type: "COLOR", value: "#dcf0ff" },
    "brand/border": { type: "COLOR", value: "#0066be" },

    // Semantic colors (DADS hue invariants + >= 4.5:1 text / >= 3.0:1 border)
    "semantic/pass-fg": { type: "COLOR", value: "#115a36" },
    "semantic/pass-bg": { type: "COLOR", value: "#e6f5ec" },
    "semantic/pass-border": { type: "COLOR", value: "#1d8b56" },
    "semantic/warn-fg": { type: "COLOR", value: "#8b3200" },
    "semantic/warn-bg": { type: "COLOR", value: "#fbf5e0" },
    "semantic/warn-border": { type: "COLOR", value: "#927200" },
    "semantic/danger-fg": { type: "COLOR", value: "#a90000" },
    "semantic/danger-bg": { type: "COLOR", value: "#fdeeee" },
    "semantic/danger-border": { type: "COLOR", value: "#ce0000" },
    "semantic/info-fg": { type: "COLOR", value: "#1a1a1a" },
    "semantic/info-bg": { type: "COLOR", value: "#f2f2f2" },
    "semantic/info-border": { type: "COLOR", value: "#767676" },

    // Immutable DADS focus & link tokens
    "focus/outline": { type: "COLOR", value: "#000000" },
    "focus/ring": { type: "COLOR", value: "#ffd43d" },
    "link/default": { type: "COLOR", value: "#00118f" },
    "link/visited": { type: "COLOR", value: "#5109ad" },

    // Radius tokens
    "radius/sm": { type: "FLOAT", value: 4 },
    "radius/md": { type: "FLOAT", value: 8 },
    "radius/lg": { type: "FLOAT", value: 12 },
    "radius/pill": { type: "FLOAT", value: 9999 },
  };

  function hexToRgba(hex) {
    const clean = hex.replace("#", "");
    return {
      r: parseInt(clean.slice(0, 2), 16) / 255,
      g: parseInt(clean.slice(2, 4), 16) / 255,
      b: parseInt(clean.slice(4, 6), 16) / 255,
      a: 1,
    };
  }

  const collections = await figma.variables.getLocalVariableCollectionsAsync();
  let collection =
    collections.find((c) => c.id === TARGET_COLLECTION_ID) ||
    collections.find((c) => c.name === TARGET_COLLECTION_NAME);

  if (!collection) {
    collection = figma.variables.createVariableCollection("EstateScope DADS Tokens");
  }

  const modeId = collection.defaultModeId;
  const existingVars = await figma.variables.getLocalVariablesAsync();
  const byName = new Map(
    existingVars
      .filter((v) => v.variableCollectionId === collection.id)
      .map((v) => [v.name, v]),
  );

  const updated = [];
  const created = [];

  for (const [name, spec] of Object.entries(TOKENS)) {
    let variable = byName.get(name);
    if (!variable) {
      variable = figma.variables.createVariable(name, collection, spec.type);
      created.push(name);
    } else {
      updated.push(name);
    }
    const val = spec.type === "COLOR" ? hexToRgba(spec.value) : spec.value;
    variable.setValueForMode(modeId, val);
  }

  return {
    fileKey: "5mz0A5nzt3RctsNkGUNYeJ",
    collectionId: collection.id,
    collectionName: collection.name,
    updatedCount: updated.length,
    createdCount: created.length,
    updated,
    created,
  };
}

// Export for module consumers or execute directly inside Figma Plugin / use_figma
if (typeof figma !== "undefined") {
  return syncEstateScopeDadsVariables();
}
