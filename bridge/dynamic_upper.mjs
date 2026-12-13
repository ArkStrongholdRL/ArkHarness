import { isDeepStrictEqual } from 'node:util';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { toViews } from './screen.mjs';

const CONTRACT_FIELDS = [
  'dataId', 'version', 'dim', 'actions', 'blocks', 'ids', 'vocab', 'act',
  'dynamicUpper', 'bonds', 'kinds', 'limits', 'v8', 'upperEquip',
];

export async function loadDynamicUpper(enginePath) {
  const load = (name) => import(pathToFileURL(resolve(enginePath, 'tools/rl', name)).href);
  const [{ Encoder, ACT, REWARDS }, plans, { SPEnv }, { isUpperEquipment }] = await Promise.all([
    load('spec.mjs'), load('dynamic_plan.mjs'), load('env.mjs'), load('upper_equip.mjs'),
  ]);
  function syncPlan(m, ps, plan) {
    ps._upperPrimary = plan?.P ?? null;
  }

  function validate(gd, contract) {
    const options = plans.planOptions({
      dynamic: true, assign: 'order', order: contract.dynamicUpper.order,
      switch: false, roster: false,
    });
    const encoder = new Encoder(gd, { version: 3, v8: true, upperEquip: true });
    const env = Object.assign(Object.create(SPEnv.prototype), { encoder, natPlan: options });
    const spec = plans.planSpec(encoder, options, env._planWidth());
    const differences = CONTRACT_FIELDS.filter((field) => !isDeepStrictEqual(spec[field], contract[field]));
    if (differences.length) throw new Error(`Dynamic checkpoint mismatch: ${differences.join(', ')}`);
    return { encoder, env, spec, options };
  }

  function encode(m, ps, state, ctx, contract) {
    const { encoder, env, spec, options } = validate(m.gd, contract);
    const { pub, own } = toViews(state, m.gd);
    for (const piece of [...own.hand, ...own.temp, ...own.board]) {
      if (piece?.items) piece.items = piece.items.map((id) => typeof id === 'string' ? { id } : id);
    }
    const owned = Encoder.owned(own);
    const rosterKnown = m.gd.isSolo || Array.isArray(pub.drawnDisabledBonds);
    const candidates = rosterKnown
      ? plans.bondCandidates(m, ps, own, owned, spec.dynamicUpper.bonds, options.primaryPool)
      : [];
    const initialized = rosterKnown && ctx.planReady && plans.primaryPlanReady(m, own.bandId);
    const tracked = state.self.policyPlan?.P;
    const primary = initialized
      ? plans.availablePrimaryBonds(m, ps.gd, [tracked]).has(tracked) ? tracked : plans.openPrimary(candidates, options)
      : null;
    const policyPlan = initialized ? plans.currentPlan(m, ps, primary, owned, options.secondary) : null;
    syncPlan(m, ps, policyPlan);

    const obs = new Float32Array(spec.dim);
    const mask = new Uint8Array(spec.actions);
    const rewardOnly = ctx.kind === 'reward' || ctx.kind === 'personal';
    const sel = ctx.selectedUid == null ? -1 : owned.findIndex((p) => p?.uid === ctx.selectedUid);
    if (ctx.kind === 'target' && sel < 0) throw new Error('Selected equipment UID is missing');
    const publicView = m.publicView, privateView = ps.privateView;
    try {
      m.publicView = () => pub;
      ps.privateView = () => own;
      encoder.encode(m, ps, {
        ...ctx, kind: rewardOnly ? 'prep' : ctx.kind, rewardOnly,
        plan: policyPlan, newUids: new Set(ctx.newUids), soldBases: new Set(ctx.soldBases),
        upperChoices: true, sel,
      }, obs, mask);
    } finally {
      m.publicView = publicView;
      ps.privateView = privateView;
    }
    if (policyPlan) env._planObs(own.bonds, policyPlan, obs, spec.blocks.plan.offset);
    plans.writePlanCandidates(spec, candidates, policyPlan, m.round, null, false, obs, mask);
    plans.writeOwned(spec, ps, own, owned, policyPlan, obs, options.primaryPool);
    if (ctx.kind === 'prep') {
      plans.maskPrimarySales(ps, owned, policyPlan?.P, mask);
      if (mask.subarray(ACT.PERSONAL, ACT.CARD).some(Boolean)
          || mask.subarray(ACT.REWARD, ACT.REWARD + REWARDS).some(
            (legal, i) => legal && !own.shop.rewardOffer?.slots[i]?.price
          )) mask[ACT.END] = 0;
    }
    mask.fill(0, spec.dynamicUpper.baseActions);
    return { obs: Array.from(obs), mask: Array.from(mask), ownedUids: owned.map((p) => p?.uid ?? null), policyPlan };
  }
  return { validate, encode, syncPlan, isUpperEquipment };
}
