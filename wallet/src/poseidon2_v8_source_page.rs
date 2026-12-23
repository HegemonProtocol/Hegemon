//! Only independent source verification and recipient trials run on workers.
//! The ordered pass owns the canonical parent, tree positions and nullifiers.
use super::*;
use crate::private_spend::{
    IssuedPrivateSpendAddresses, PrivateSpendScanner, PrivateSpendTrial, RecoveredPrivateSpendNote,
    StoredPrivateSpendNote,
};
use protocol_shielded_pool::private_spend_transport::DecodedPrivateSpend;
use std::sync::Mutex;
use synthetic_crypto::private_note_payload::NoteState;

type Scan<'a> = (&'a DerivedKeys, &'a IssuedPrivateSpendAddresses);

pub(super) fn payout_height(
    issued: &IssuedPrivateSpendAddresses,
    context: LaunchWalletContext,
) -> Result<Option<u64>, WalletError> {
    match (issued.solo_chain, issued.solo_height) {
        (None, None) => Ok(None),
        (Some(chain), Some(height)) if chain == context.chain_id() && height > 0 => {
            Ok(Some(height))
        }
        _ => Err(invalid(
            "private payout child differs from pinned chain or height",
        )),
    }
}

// False denotes the root. Child recovery is restricted to ordinary notes at
// index zero, independent of the root's issuance and restore coverage.
type Match = (RecoveredPrivateSpendNote, bool);

fn trial(
    decoded: &DecodedPrivateSpend<'_>,
    slot: usize,
    root: Option<&PrivateSpendScanner<'_>>,
    child: Option<&PrivateSpendScanner<'_>>,
) -> Result<Option<Match>, WalletError> {
    let recover = |scanner: &PrivateSpendScanner<'_>| {
        scanner.recover(
            decoded.public.relation_digest,
            decoded.public.chain_id,
            slot as u8,
            decoded.public.commitments[slot],
            decoded.ciphertexts[slot],
        )
    };
    if let Some(note) = root.map(recover).transpose()?.flatten() {
        return Ok(Some((note, false)));
    }
    if let Some(owner) = child {
        if let Some(note) = recover(owner)?.filter(|note| {
            note.address_index == 0 && matches!(&note.payload.state, NoteState::Ordinary { .. })
        }) {
            return Ok(Some((note, true)));
        }
    }
    Ok(None)
}

pub(super) struct OutputTrial {
    slot: usize,
    commitment: Poseidon2V8Digest,
    // Keep misses compact. The authenticated payload zeroizes on drop.
    found: Option<Box<Match>>,
    restore_candidates: Vec<PrivateSpendTrial>,
}

pub(super) enum PrivateTrials<'a> {
    Live(Option<PrivateSpendScanner<'a>>),
    Prepared(std::vec::IntoIter<OutputTrial>),
}

impl PrivateTrials<'_> {
    pub(super) fn next(
        &mut self,
        decoded: &DecodedPrivateSpend<'_>,
        slot: usize,
        child: Option<&PrivateSpendScanner<'_>>,
    ) -> Result<Option<Match>, WalletError> {
        match self {
            Self::Live(root) => trial(decoded, slot, root.as_ref(), child),
            Self::Prepared(outputs) => {
                let output = outputs
                    .next()
                    .filter(|o| {
                        o.slot == slot
                            && o.commitment == decoded.public.commitments[slot]
                            && o.restore_candidates.is_empty()
                    })
                    .ok_or(invalid(
                        "prepared private output differs from canonical occurrence",
                    ))?;
                Ok(output.found.map(|found| *found))
            }
        }
    }

    pub(super) fn finish(self) -> Result<(), WalletError> {
        if matches!(self, Self::Prepared(outputs) if outputs.len() != 0) {
            return Err(invalid("unconsumed prepared private outputs"));
        }
        Ok(())
    }
}

struct BlockTrials {
    solo_height: Option<u64>,
    outputs: Vec<OutputTrial>,
}

impl BlockTrials {
    fn resolve_restore(
        &mut self,
        registry: &mut IssuedPrivateSpendAddresses,
    ) -> Result<(), WalletError> {
        // Exactly the serial precedence: issued indices in ascending order,
        // then the undiscovered portion of the restore range, also ascending.
        for output in &mut self.outputs {
            if let Some((_, result)) = std::mem::take(&mut output.restore_candidates)
                .into_iter()
                .min_by_key(|(index, _)| (!registry.contains(*index), *index))
            {
                output.found = Some(Box::new((result?, false)));
            }
        }
        // Discovery takes effect only after both slots of every action.
        for output in &self.outputs {
            if let Some((note, false)) = output.found.as_deref() {
                registry.record_issued(note.address_index);
            }
        }
        Ok(())
    }
}

fn scan_action(
    decoded: &DecodedPrivateSpend<'_>,
    root: &PrivateSpendScanner<'_>,
    child: Option<&PrivateSpendScanner<'_>>,
) -> Result<[OutputTrial; 2], WalletError> {
    let scan_slot = |slot: usize| -> Result<OutputTrial, WalletError> {
        let commitment = decoded.public.commitments[slot];
        let mut restore_candidates = Vec::new();
        let found = if root.restoring() {
            restore_candidates = root
                .trials(
                    decoded.public.relation_digest,
                    decoded.public.chain_id,
                    slot as u8,
                    commitment,
                    decoded.ciphertexts[slot],
                )?
                .collect();
            if restore_candidates.is_empty() {
                // Discoveries reorder the same set. A miss remains a miss.
                trial(decoded, slot, None, child)?
            } else {
                None
            }
        } else {
            trial(decoded, slot, Some(root), child)?
        };
        Ok(OutputTrial {
            slot,
            commitment,
            found: found.map(Box::new),
            restore_candidates,
        })
    };
    Ok([scan_slot(0)?, scan_slot(1)?])
}

/// A single-use receipt for these immutable bytes and this exact launch
/// context. No externally supplied proof marker or replacement body is accepted.
pub(crate) struct PreparedSourceBlock<'a> {
    block: &'a Poseidon2V8CanonicalBlock,
    context: LaunchWalletContext,
    trials: Option<BlockTrials>,
}

impl<'a> PreparedSourceBlock<'a> {
    pub(crate) fn block(&self) -> &'a Poseidon2V8CanonicalBlock {
        self.block
    }

    pub(crate) fn apply(
        self,
        mirror: &mut Poseidon2V8WalletState,
        keys: Option<&DerivedKeys>,
    ) -> Result<(Poseidon2V8SyncDelta, Vec<StoredPrivateSpendNote>), WalletError> {
        if self.trials.is_some() != keys.is_some() {
            return Err(invalid("prepared private scan mode changed"));
        }
        let index = mirror.blocks.len();
        let delta =
            mirror.apply_launch_block_inner(self.block, keys, self.context, true, false, false)?;
        let recovered = match (self.trials, keys) {
            (Some(trials), Some(keys)) => mirror.recover_private_spend_occurrences(
                self.block,
                index,
                keys,
                PrivateTrials::Prepared(trials.outputs.into_iter()),
                trials.solo_height,
                self.context,
            )?,
            _ => Vec::new(),
        };
        Ok((delta, recovered))
    }
}

/// The caller holds its wallet lock throughout preparation and ordered apply.
/// A page has one ownership mode. The pre-creation prefix gets no keys.
pub(crate) fn prepare_source_page<'a>(
    blocks: &'a [Poseidon2V8CanonicalBlock],
    context: LaunchWalletContext,
    scan: Option<Scan<'_>>,
    workers: usize,
) -> Result<Vec<PreparedSourceBlock<'a>>, WalletError> {
    // Probe every height, including empty blocks. Flatten in canonical order
    // so proofs sharing a block can run on separate cores.
    let mut jobs = Vec::new();
    for (index, block) in blocks.iter().enumerate() {
        Poseidon2V8WalletState::check_private_spend_source_height(block.height, context)?;
        jobs.extend(block.action_bytes.iter().map(|bytes| (index, bytes)));
    }
    let solo_height = scan
        .map(|(_, issued)| payout_height(issued, context))
        .transpose()?
        .flatten();
    let child = scan
        .zip(solo_height)
        .map(|((keys, _), height)| keys.solo_payout_keys(context.chain_id(), height));
    // One bounded cache per identity across workers. No keys are retained in
    // prepared blocks. Only the ordered pass resolves restore precedence.
    let root_scan = scan.map(|(keys, issued)| PrivateSpendScanner::new(keys, issued));
    let child_issued = IssuedPrivateSpendAddresses::default();
    let child_scan = child
        .as_ref()
        .map(|keys| PrivateSpendScanner::new(keys, &child_issued));
    let verified = ordered_parallel_map(&jobs, workers, |&(index, encoded)| {
        let mut outputs = None;
        Poseidon2V8WalletState::verify_private_spend_source_action(
            encoded,
            context,
            blocks[index].height,
            |decoded| {
                if let Some(root) = &root_scan {
                    outputs = Some(scan_action(decoded, root, child_scan.as_ref())?);
                }
                Ok(())
            },
        )?;
        Ok((index, outputs))
    })?;

    let mut page: Vec<_> = blocks
        .iter()
        .map(|block| PreparedSourceBlock {
            block,
            context,
            trials: scan.map(|_| BlockTrials {
                solo_height,
                outputs: Vec::new(),
            }),
        })
        .collect();
    for (index, outputs) in verified {
        if let Some(outputs) = outputs {
            page[index]
                .trials
                .as_mut()
                .ok_or(invalid("prepared scan missing"))?
                .outputs
                .extend(outputs);
        }
    }
    // Discoveries reorder the same covered set. Keep a local copy so each
    // block resolves its candidates in the serial order before application.
    if let Some((_, issued)) = scan.filter(|(_, issued)| issued.restore_search.is_some()) {
        let mut registry = issued.clone();
        for prepared in &mut page {
            prepared
                .trials
                .as_mut()
                .ok_or(invalid("prepared restore trials missing"))?
                .resolve_restore(&mut registry)?;
        }
    }
    Ok(page)
}

// Jobs borrow disjoint output slots. Only dequeueing takes the mutex. A page
// may contain many cheap rewards and a few much more expensive proofs.
fn ordered_parallel_map<I: Sync, T: Send>(
    jobs: &[I],
    workers: usize,
    work: impl Fn(&I) -> Result<T, WalletError> + Sync,
) -> Result<Vec<T>, WalletError> {
    let count = workers.clamp(1, 8).min(jobs.len());
    if count <= 1 {
        return jobs.iter().map(work).collect();
    }
    let mut results = Vec::with_capacity(jobs.len());
    results.resize_with(jobs.len(), || {
        Err(invalid("private scan worker left an action unfinished"))
    });
    let jobs = Mutex::new(jobs.iter().zip(&mut results));
    let run = || loop {
        let job = jobs
            .lock()
            .map_err(|_| invalid("private scan queue poisoned"))?
            .next();
        let Some((block, output)) = job else {
            return Ok(());
        };
        *output = work(block);
    };
    std::thread::scope(|scope| {
        let mut handles = Vec::with_capacity(count);
        let mut status = Ok(());
        for _ in 0..count {
            match std::thread::Builder::new().spawn_scoped(scope, run) {
                Ok(handle) => handles.push(handle),
                Err(_) => {
                    status = Err(invalid("could not start private scan worker"));
                    break;
                }
            }
        }
        for handle in handles {
            status = status.and(
                handle
                    .join()
                    .unwrap_or(Err(invalid("private scan worker failed"))),
            );
        }
        status
    })?;
    // The earliest failing action wins, regardless of worker completion order.
    results.into_iter().collect()
}

#[cfg(test)]
#[path = "poseidon2_v8_source_page_tests.rs"]
mod tests;
