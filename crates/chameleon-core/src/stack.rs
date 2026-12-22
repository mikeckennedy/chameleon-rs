//! A native stack budget for the compile stages that recurse over what they read (nested
//! elements, nested expression prefixes, long Python expressions).
//!
//! A Rust stack overflow can't be caught: it kills the host process. Chameleon raises
//! `RecursionError` on the same templates (CPython's recursion limit), so a recursive step
//! calls [`enter`], which fails once the recursion has used [`BUDGET`] bytes of stack since the
//! outermost guarded call on this thread, or once less than [`RESERVE`] of the thread's stack is
//! left (a small thread stack, or one the caller had mostly used already). Both are measured,
//! not depth counts, so they hold whatever the frame sizes of the build (debug, release, PGO)
//! and however the stages nest inside each other. The budget also keeps a compile shallow
//! enough for the later stages, which walk the result without a guard.

use std::cell::Cell;

/// Stack the guarded recursion may use: well within a 2 MiB thread stack (Rust's default for
/// spawned threads, which servers such as Granian run Python on), leaving room for the
/// Python frames above it, and deeper than Chameleon goes at the default recursion limit.
pub const BUDGET: usize = 1024 * 1024;

/// Stack a guarded step needs left: room for the frames until the next guarded step.
pub const RESERVE: usize = 32 * 1024;

/// The guarded recursion running on a thread.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Recursion {
    /// The stack address at the outermost guarded call.
    base: usize,
    /// How many guarded calls are active; `0`: none.
    depth: usize,
    /// Stack it may use below `base`: [`BUDGET`], or what [`elsewhere`] left of it.
    budget: usize,
}

const IDLE: Recursion = Recursion { base: 0, depth: 0, budget: BUDGET };

thread_local! {
    static RECURSION: Cell<Recursion> = const { Cell::new(IDLE) };
}

/// The recursion went past [`BUDGET`], or left less than [`RESERVE`] of the stack.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
#[error("maximum recursion depth exceeded while compiling the template")]
pub struct TooDeep;

/// Held for the duration of one recursive step.
#[derive(Debug)]
#[must_use]
pub struct Guard(());

/// Enters one recursive step: `Err(TooDeep)` once the recursion uses more than [`BUDGET`], or
/// less than [`RESERVE`] of the stack is left.
pub fn enter() -> Result<Guard, TooDeep> {
    // `None` where the platform doesn't tell; the budget still applies.
    if stacker::remaining_stack().is_some_and(|left| left < RESERVE) {
        return Err(TooDeep);
    }
    let here = address();
    RECURSION.with(|cell| {
        let current = cell.get();
        if current.depth == 0 {
            cell.set(Recursion { base: here, depth: 1, budget: BUDGET });
            return Ok(Guard(()));
        }
        // The stack grows down (x86_64, aarch64). A base deeper than this frame (a lower
        // address), left by a compile suspended on another greenlet of this thread, counts as
        // nothing used, never a false error: the remaining-stack check above still holds.
        if current.base.saturating_sub(here) > current.budget {
            return Err(TooDeep);
        }
        cell.set(Recursion { depth: current.depth + 1, ..current });
        Ok(Guard(()))
    })
}

/// Room for one step of a later stage's walk over the compiled tree (resolving its expressions,
/// lowering it): `Err(TooDeep)` once less than [`RESERVE`] of the stack is left. A step of
/// those walks is one node, and an element with many attributes is a dozen nodes deep (a
/// define around a condition around a repeat ...), so they can nest deeper than the build
/// that [`enter`] guarded: 90 such elements overflowed a 512 KiB stack in the lowering, killing
/// the process, where the build stops at 123.
pub fn room() -> Result<(), TooDeep> {
    if stacker::remaining_stack().is_some_and(|left| left < RESERVE) {
        return Err(TooDeep);
    }
    Ok(())
}

impl Drop for Guard {
    fn drop(&mut self) {
        RECURSION.with(|cell| {
            let current = cell.get();
            cell.set(if current.depth <= 1 { IDLE } else { Recursion { depth: current.depth - 1, ..current } });
        });
    }
}

/// The stack [`elsewhere`] runs on (on Unix, pages are only committed when touched).
const OTHER_STACK: usize = 8 * BUDGET;

/// Whether less than `need` bytes of this thread's stack are left (or the platform doesn't tell).
#[must_use]
pub fn lacks(need: usize) -> bool {
    stacker::remaining_stack().is_none_or(|left| left < need)
}

/// Runs `f` on a large stack of its own, for code that recurses with no check of the stack:
/// CPython's parser and compiler before 3.14. The guarded recursion inside `f` may go only as
/// deep as it could have here, because its result is walked, evaluated and dropped here.
///
/// `f` must not switch greenlets: greenlet saves and restores the thread's own stack only. What
/// `f` runs of the user's (a warnings hook, a finalizer) could, so use this only where the
/// stack is short.
pub fn elsewhere<T>(f: impl FnOnce() -> T) -> T {
    /// Puts the thread's recursion back, on a panic too.
    struct Restore(Recursion);
    impl Drop for Restore {
        fn drop(&mut self) {
            RECURSION.set(self.0);
        }
    }

    let outer = RECURSION.get();
    let used = if outer.depth == 0 { 0 } else { outer.base.saturating_sub(address()) };
    let left = stacker::remaining_stack().map_or(BUDGET, |left| left.saturating_sub(RESERVE));
    let budget = outer.budget.saturating_sub(used).min(left);
    let _restore = Restore(outer);
    stacker::grow(OTHER_STACK, || {
        RECURSION.set(Recursion { base: address(), depth: 1, budget });
        f()
    })
}

/// Stack a render needs left when it starts (see [`render_room`]): its own frames (the VM, a
/// value's conversion, the Python calls an expression makes; a level of nesting through Python
/// costs about 8 KiB on CPython 3.13) and the Python frames above it, with room to spare, but
/// small enough that a thread with a small stack (512 KiB) can still nest a few dozen levels.
pub const RENDER_RESERVE: usize = 128 * 1024;

/// Stack a clone of a compiled subtree may use ([`deep_clone`]): the guarded compile nests at
/// most [`BUDGET`] of `visit` frames, and the derived `Clone` takes about 2.5 times that per
/// element (five `Node::clone` frames of ~1.8 KiB against one `visit_element` of ~3.9 KiB).
const CLONE_STACK: usize = 4 * BUDGET;

/// `value.clone()` for a compiled tree as deep as the guarded compile allows, on a stack of its
/// own when the thread's has less than that left: the derived `Clone` recurses with no guard,
/// and on a thread with a small stack (512 KiB to 1 MiB) a fill-slot body nested just under
/// the compile's limit overflowed it, killing the process.
pub fn deep_clone<T: Clone>(value: &T) -> T {
    stacker::maybe_grow(CLONE_STACK, CLONE_STACK, || value.clone())
}

/// Whether a render may start on this thread's stack: `Err(TooDeep)` once less than
/// [`RENDER_RESERVE`] is left. The VM itself doesn't recurse (macros and slots are frames on
/// its own stack), but a render can be nested through Python: a value whose `__html__` or a
/// helper that renders another template, which may render another, as deep as the data goes.
/// Each level costs a few KiB of native stack, and CPython before 3.14 counts only Python
/// frames, so without this a deep enough nesting on a thread with a small stack (a server's
/// worker thread) would overflow it and kill the process instead of raising `RecursionError`.
pub fn render_room() -> Result<(), TooDeep> {
    // `None` where the platform doesn't tell: CPython's own limit is all there is.
    if stacker::remaining_stack().is_some_and(|left| left < RENDER_RESERVE) {
        return Err(TooDeep);
    }
    Ok(())
}

/// Expressions nested at most this deep are evaluated without a check ([`eval_room`]): their
/// recursion (under 30 KiB, measured) fits in the room [`render_room`] left.
pub const SHALLOW_EXPR: u32 = 64;

/// Stack a level of an expression's evaluation may take: about twice the most measured (440
/// bytes a level for arithmetic, 200 for an attribute chain).
const EVAL_LEVEL: usize = 1024;

/// Whether an expression nested `depth` levels deep may be evaluated on this thread's stack:
/// `Err(TooDeep)` unless its recursion and [`RENDER_RESERVE`] fit in what is left. The compile's
/// budget is measured on the compiling thread; a render can run on another with a smaller
/// stack, where the deepest expressions it allows (a few hundred levels of `a + a + ...`) once
/// overflowed 256 KiB, killing the process.
pub fn eval_room(depth: u32) -> Result<(), TooDeep> {
    let need = usize::try_from(depth).map_or(usize::MAX, |depth| depth.saturating_mul(EVAL_LEVEL));
    if stacker::remaining_stack().is_some_and(|left| left < need.saturating_add(RENDER_RESERVE)) {
        return Err(TooDeep);
    }
    Ok(())
}

/// The address of a local in the caller's frame: how far the stack has grown.
#[inline(never)]
fn address() -> usize {
    let marker = 0u8;
    std::ptr::from_ref(std::hint::black_box(&marker)).addr()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn recurse(n: usize) -> Result<usize, TooDeep> {
        let _guard = enter()?;
        let pad = std::hint::black_box([0u8; 512]);
        if n == 0 { Ok(usize::from(pad[0])) } else { recurse(n - 1).map(|d| d + 1) }
    }

    #[test]
    fn shallow_recursion_passes_and_resets() {
        assert_eq!(recurse(100), Ok(100));
        assert_eq!(RECURSION.get(), IDLE);
    }

    #[test]
    fn a_small_stack_is_too_deep_before_it_overflows() {
        // Less stack than the budget: the stack left is what stops it.
        let deep = std::thread::Builder::new()
            .stack_size(192 * 1024)
            .spawn(|| (recurse(1_000_000), RECURSION.get()))
            .expect("spawn");
        assert_eq!(deep.join().expect("join"), (Err(TooDeep), IDLE));
    }

    #[test]
    fn deep_recursion_is_too_deep_and_resets() {
        let deep = std::thread::Builder::new()
            .stack_size(4 * BUDGET)
            .spawn(|| (recurse(1_000_000), RECURSION.get()))
            .expect("spawn");
        assert_eq!(deep.join().expect("join"), (Err(TooDeep), IDLE));
    }

    #[test]
    fn elsewhere_has_room_but_allows_no_deeper_recursion() {
        let depth = |n: usize| (0..n).rev().step_by(8).find(|&n| recurse(n).is_ok()).unwrap_or(0);
        let run = std::thread::Builder::new()
            .stack_size(256 * 1024)
            .spawn(move || {
                let _outer = enter();
                let before = RECURSION.get();
                let here = depth(2000);
                let (there, left) = elsewhere(|| (depth(2000), stacker::remaining_stack()));
                (here, there, left, before == RECURSION.get())
            })
            .expect("spawn");
        let (here, there, left, restored) = run.join().expect("join");
        assert!(left.is_none_or(|left| left > 4 * BUDGET), "{left:?}");
        assert!(here > 0 && here.abs_diff(there) <= here / 10 + 8, "{here} {there}");
        assert!(restored);
    }

    #[test]
    fn elsewhere_restores_the_recursion_after_a_panic() {
        let _outer = enter();
        let before = RECURSION.get();
        assert!(std::panic::catch_unwind(|| elsewhere(|| panic!("expected"))).is_err());
        assert_eq!(RECURSION.get(), before);
    }
}
