//! Process one bounded page in a direct transaction or replay. Workers only
//! borrow the input blocks and read-only wallet keys during preparation.
use super::*;
use crate::poseidon2_v8_sync::launch_sync::{prepare_source_page, PreparedSourceBlock};
use crate::poseidon2_v8_sync::{
    MAX_NATIVE_ACTION_BODY_CHUNK_BYTES, MAX_NATIVE_BLOCK_ACTIONS, MAX_NATIVE_BLOCK_ACTION_BYTES,
    MAX_NATIVE_PAGE_BLOCKS,
};
use crate::private_spend_rpc::SourcePrivateSpendAuthority;

pub(crate) fn scan_workers() -> Result<usize, WalletError> {
    if cfg!(target_family = "wasm") {
        return Ok(1);
    }
    let Some(value) = std::env::var_os("HEGEMON_WALLET_SCAN_WORKERS") else {
        return Ok(std::thread::available_parallelism().map_or(1, |n| n.get().min(4)));
    };
    parse_scan_workers(&value)
}

fn parse_scan_workers(value: &std::ffi::OsStr) -> Result<usize, WalletError> {
    value
        .to_str()
        .and_then(|s| s.parse::<usize>().ok())
        .filter(|n| (1..=8).contains(n))
        .ok_or(WalletError::InvalidArgument(
            "HEGEMON_WALLET_SCAN_WORKERS must be 1 through 8",
        ))
}

impl WalletStore {
    /// Apply a contiguous page from the trusted node in canonical order.
    /// A failed page publishes no intermediate state. Oversized RPC bodies
    /// arrive through the single-block fallback and keep its existing limits.
    pub fn apply_private_spend_source_page(
        &self,
        blocks: &[Poseidon2V8CanonicalBlock],
        token: &SourcePrivateSpendAuthority,
    ) -> Result<Vec<Poseidon2V8SyncDelta>, WalletError> {
        self.apply_source_page_inner(None, blocks, token)
    }

    pub(crate) fn apply_source_page_inner(
        &self,
        replay: Option<&mut SharedReplay<'_>>,
        blocks: &[Poseidon2V8CanonicalBlock],
        token: &SourcePrivateSpendAuthority,
    ) -> Result<Vec<Poseidon2V8SyncDelta>, WalletError> {
        if blocks.is_empty() || blocks.len() > MAX_NATIVE_PAGE_BLOCKS as usize {
            return Err(WalletError::InvalidArgument(
                "invalid canonical page length",
            ));
        }
        let workers = scan_workers()?;
        let context = token.context();
        let mut remaining = if blocks.len() == 1 {
            MAX_NATIVE_BLOCK_ACTION_BYTES
        } else {
            MAX_NATIVE_ACTION_BODY_CHUNK_BYTES
        };
        for block in blocks {
            token.authorize(context, block.height, 1)?;
            if block.action_bytes.len() > MAX_NATIVE_BLOCK_ACTIONS {
                return Err(WalletError::InvalidArgument("too many canonical actions"));
            }
            for action in &block.action_bytes {
                if action.is_empty() {
                    return Err(WalletError::InvalidArgument("empty canonical action"));
                }
                remaining =
                    remaining
                        .checked_sub(action.len())
                        .ok_or(WalletError::InvalidArgument(
                            "canonical page exceeds byte limit",
                        ))?;
            }
        }
        let launch = Some((context, true));
        self.with_v8_commit(launch, replay, |state, _| {
            // Preserve checkpoint eligibility only by extending an already
            // validated prefix through the ordered, verified source path.
            // The marker is never promoted here. with_v8_commit clears it
            // if any ordered application, journal check or publication fails.
            let tip = state.poseidon2_v8.tip()?;
            let (mut height, mut parent) = (tip.height, tip.block_hash);
            for block in blocks {
                if height.checked_add(1) != Some(block.height) || block.parent_hash != parent {
                    return Err(WalletError::InvalidState(
                        "discontinuous canonical wallet page",
                    ));
                }
                height = block.height;
                parent = block.hash;
            }

            // Only the exclusive creation scan may skip recipient checks.
            // A replacement at the birthday itself must be scanned normally.
            let mut first_owned = blocks.len();
            for (i, block) in blocks.iter().enumerate() {
                if self.scan_block_ownership(state, context.genesis_hash(), block)? {
                    first_owned = i;
                    break;
                }
            }
            let mut deltas = Vec::with_capacity(blocks.len());
            for (range, owned) in [
                (&blocks[..first_owned], false),
                (&blocks[first_owned..], true),
            ] {
                if range.is_empty() {
                    continue;
                }
                let scan = state
                    .derived
                    .as_ref()
                    .filter(|_| owned)
                    .map(|keys| (keys, &state.private_spend_issued));
                let prepared: Vec<PreparedSourceBlock<'_>> =
                    prepare_source_page(range, context, scan, workers)?;
                for entry in prepared {
                    let block = entry.block();
                    let keys = state.derived.as_ref().filter(|_| owned);
                    let (mut delta, notes) = entry.apply(&mut state.poseidon2_v8, keys)?;
                    let private =
                        Self::reconcile_v8_block(state, Some(block), launch, owned, Some(notes))?;
                    delta.recovered = delta.recovered.saturating_add(private.recovered);
                    delta.spent = delta.spent.saturating_add(private.spent);
                    deltas.push(delta);
                }
            }
            Ok((deltas, true))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::parse_scan_workers;
    use std::ffi::OsStr;

    #[test]
    fn scan_workers_enforces_bounds() {
        for invalid in ["0", "9", "-1", "2.0", "", "many"] {
            assert!(parse_scan_workers(OsStr::new(invalid)).is_err());
        }
        for count in 1..=8 {
            assert_eq!(
                parse_scan_workers(OsStr::new(&count.to_string())).unwrap(),
                count
            );
        }
    }
}
