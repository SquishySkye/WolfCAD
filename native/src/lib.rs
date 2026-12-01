// SPDX-License-Identifier: GPL-3.0-or-later
//! WolfCAD-Rechenkerne in Rust (Runde 100).
//!
//! Python bleibt die Sprache des Programms; nur Schleifen, die numpy nicht in einem Zug erledigen kann, laufen hier.
//! Jede Funktion hat in Python einen gleichwertigen numpy-Rückfall – fehlt die Bibliothek (z. B. ohne Rust gebaut),
//! rechnet das Programm wie bisher, nur langsamer.
//!
//! Schnittstelle: reine C-Funktionen (`extern "C"`), Felder als Zeiger auf zusammenhängenden Speicher, der Python
//! gehört (numpy-Felder). Rückgabe 0 = in Ordnung.

use std::thread;

/// Zeiger, der an mehrere Threads gehen darf. Sicher, weil jeder Thread nur seinen eigenen Zellbereich schreibt
/// (siehe `wc_lbm_steps`) und gelesen nur wird, was in einem früheren, abgeschlossenen Durchgang entstand.
#[derive(Clone, Copy)]
struct Shared<T>(*mut T);
unsafe impl<T> Send for Shared<T> {}
unsafe impl<T> Sync for Shared<T> {}

/// Zahl der Richtungen des D3Q19-Gitters.
const Q: usize = 19;

/// Feste Größen eines Strömungslaufs (für beide Durchgänge eines Schritts).
struct Lattice {
    nx: usize,
    ny: usize,
    nz: usize,
    cells: usize,
    ex: [i64; Q],
    ey: [i64; Q],
    ez: [i64; Q],
    w: [f32; Q],
    opp: [usize; Q],
    tau: f32,
    turbulence: f32,
    u0: f32,
    /// Abstand der Nachbarzelle in Richtung i als Zellnummer (gilt im Inneren, ohne Umlauf am Rand)
    offset: [isize; Q],
}

impl Lattice {
    /// Zellnummer der Nachbarzelle von (x, y, z) um (dx, dy, dz), am Rand umlaufend (wie np.roll).
    #[inline(always)]
    fn neighbour(&self, x: usize, y: usize, z: usize, dx: i64, dy: i64, dz: i64) -> usize {
        let wrap = |value: usize, step: i64, size: usize| -> usize {
            ((value as i64 + step).rem_euclid(size as i64)) as usize
        };
        (wrap(x, dx, self.nx) * self.ny + wrap(y, dy, self.ny)) * self.nz + wrap(z, dz, self.nz)
    }

    /// Nachbarzelle in Richtung i (bzw. Gegenrichtung mit `sign` = -1): im Inneren nur eine Addition, am Rand
    /// mit Umlauf (die Divisionen des Umlaufs wären in jeder Zelle teuer).
    #[inline(always)]
    fn step_to(&self, cell: usize, x: usize, y: usize, z: usize, i: usize, sign: i64) -> usize {
        if x > 0 && x + 1 < self.nx && y > 0 && y + 1 < self.ny && z > 0 && z + 1 < self.nz {
            (cell as isize + sign as isize * self.offset[i]) as usize
        } else {
            self.neighbour(x, y, z, sign * self.ex[i], sign * self.ey[i], sign * self.ez[i])
        }
    }

    /// Je Fluidzelle ein Bitfeld: Bit i gesetzt, wenn der Nachbar in Richtung i Körper ist (Rückprall und Kraft).
    /// Einmal je Aufruf berechnet statt in jedem Schritt zweimal je Richtung nachzuschlagen.
    unsafe fn contacts(&self, solid: *const u8) -> Vec<u32> {
        let mut found = vec![0u32; self.cells];
        for x in 0..self.nx {
            for y in 0..self.ny {
                for z in 0..self.nz {
                    let cell = (x * self.ny + y) * self.nz + z;
                    if *solid.add(cell) != 0 {
                        continue;
                    }
                    for i in 1..Q {
                        if *solid.add(self.step_to(cell, x, y, z, i, 1)) != 0 {
                            found[cell] |= 1 << i;
                        }
                    }
                }
            }
        }
        found
    }

    /// Ein Schritt für die Gitterscheiben x0..x1 in einem Durchgang je Zelle: Stoß (BGK mit Smagorinsky-
    /// Turbulenzmodell) aus `f`, dann sofort Strömen in `g` („Push“: jede Population wandert in ihre Nachbarzelle)
    /// bzw. Rückprall am Körper. Gibt die Kraft auf den Körper aus diesen Scheiben zurück (Impulsaustausch).
    ///
    /// Jeder Platz g[i][Zelle] einer Fluidzelle wird genau einmal geschrieben: von der Fluidzelle, aus der die
    /// Population kommt, oder – liegt dort Körper – vom Rückprall in der Zelle selbst. Körperzellen strömen nicht
    /// (ihre Werte überschreibt `fix_up`); deshalb gibt es zwischen den Threads keine Schreibkonflikte.
    unsafe fn collide_stream(&self, f: Shared<f32>, g: Shared<f32>, links: Shared<u32>, solid: Shared<u8>,
                             x0: usize, x1: usize) -> [f64; 3] {
        // Hinweis: die Hüllen (Shared) gehen ganz in den Thread – nur so darf der Zeiger dorthin
        let (f, g) = (f.0 as *const f32, g.0);
        let (links, solid) = (links.0 as *const u32, solid.0 as *const u8);
        let mut force = [0.0f64; 3];
        let mut values = [0.0f32; Q];
        let mut equilibrium = [0.0f32; Q];
        for x in x0..x1 {
            for y in 0..self.ny {
                for z in 0..self.nz {
                    let cell = (x * self.ny + y) * self.nz + z;
                    if *solid.add(cell) != 0 {
                        continue;
                    }
                    // Dichte und Geschwindigkeit der Zelle
                    let (mut rho, mut mx, mut my, mut mz) = (0.0f32, 0.0f32, 0.0f32, 0.0f32);
                    for i in 0..Q {
                        let value = *f.add(i * self.cells + cell);
                        values[i] = value;
                        rho += value;
                        mx += self.ex[i] as f32 * value;
                        my += self.ey[i] as f32 * value;
                        mz += self.ez[i] as f32 * value;
                    }
                    let (ux, uy, uz) = if x == 0 {
                        rho = 1.0; // Einlass: feste Anströmung in der ersten Gitterscheibe
                        (self.u0, 0.0, 0.0)
                    } else {
                        (mx / rho, my / rho, mz / rho)
                    };
                    let usq = ux * ux + uy * uy + uz * uz;
                    // Gleichgewicht und Impulsfluss des Nichtgleichgewichts (für die lokale Relaxationszeit)
                    let (mut pxx, mut pyy, mut pzz, mut pxy, mut pyz, mut pzx) = (0.0f32, 0.0, 0.0, 0.0, 0.0, 0.0);
                    for i in 0..Q {
                        let (cx, cy, cz) = (self.ex[i] as f32, self.ey[i] as f32, self.ez[i] as f32);
                        let eu = cx * ux + cy * uy + cz * uz;
                        let eq = (eu * eu * 4.5 + 3.0 * eu + (1.0 - 1.5 * usq)) * (self.w[i] * rho);
                        equilibrium[i] = eq;
                        let neq = values[i] - eq;
                        pxx += cx * cx * neq;
                        pyy += cy * cy * neq;
                        pzz += cz * cz * neq;
                        pxy += cx * cy * neq;
                        pyz += cy * cz * neq;
                        pzx += cx * cz * neq;
                    }
                    let q = (pxx * pxx + pyy * pyy + pzz * pzz + 2.0 * (pxy * pxy + pyz * pyz + pzx * pzx)).sqrt();
                    let tau_eff = 0.5 * (self.tau + (self.tau * self.tau + self.turbulence * q / rho).sqrt());
                    let touching = *links.add(cell);
                    let interior = x > 0 && x + 1 < self.nx && y > 0 && y + 1 < self.ny && z > 0 && z + 1 < self.nz;
                    for i in 0..Q {
                        let post = if i == 0 {
                            equilibrium[0]
                        } else {
                            values[i] - (values[i] - equilibrium[i]) / tau_eff
                        };
                        if touching & (1 << i) != 0 {
                            // läuft in den Körper: Kraft aufnehmen und in Gegenrichtung zurückprallen
                            force[0] += 2.0 * post as f64 * self.ex[i] as f64;
                            force[1] += 2.0 * post as f64 * self.ey[i] as f64;
                            force[2] += 2.0 * post as f64 * self.ez[i] as f64;
                            *g.add(self.opp[i] * self.cells + cell) = post;
                        } else {
                            let target = if interior {
                                (cell as isize + self.offset[i]) as usize
                            } else {
                                self.neighbour(x, y, z, self.ex[i], self.ey[i], self.ez[i])
                            };
                            *g.add(i * self.cells + target) = post;
                        }
                    }
                }
            }
        }
        force
    }

    /// Nach dem Durchgang aller Threads: Ruhe in den Körperzellen, feste Anströmung am Einlass, Nullgradient am
    /// Auslass (letzte Scheibe = vorletzte) – in dieser Reihenfolge wie in der numpy-Fassung.
    unsafe fn fix_up(&self, g: *mut f32, solid_cells: &[usize], inlet: *const f32) {
        for &cell in solid_cells {
            for i in 0..Q {
                *g.add(i * self.cells + cell) = self.w[i];
            }
        }
        let slab = self.ny * self.nz;
        for i in 0..Q {
            let base = g.add(i * self.cells);
            std::ptr::copy_nonoverlapping(inlet.add(i * slab), base, slab);
            std::ptr::copy_nonoverlapping(base.add((self.nx - 2) * slab), base.add((self.nx - 1) * slab), slab);
        }
    }
}

/// Teilt die Gitterscheiben 0..nx gleichmäßig auf `threads` Bereiche auf.
fn ranges(nx: usize, threads: usize) -> Vec<(usize, usize)> {
    let parts = threads.clamp(1, nx.max(1));
    (0..parts).map(|k| (k * nx / parts, (k + 1) * nx / parts)).filter(|(a, b)| b > a).collect()
}

/// Rechnet `steps` Schritte des Lattice-Boltzmann-Verfahrens (D3Q19, BGK + Smagorinsky) – genau wie die
/// numpy-Fassung in `wolfcad/core/physics.py` (`flow`), aber in einem Durchgang je Zelle statt vieler
/// Feldoperationen und parallel über die Gitterscheiben.
///
/// * `f`, `g`: Verteilungen, je 19 × nx × ny × nz float32 (Reihenfolge Richtung, x, y, z); `g` ist Arbeitsspeicher.
///   Das Ergebnis steht danach in `f`.
/// * `solid`: 1 = Körperzelle (nx × ny × nz Bytes); `inlet`: Verteilung am Einlass (19 × ny × nz).
/// * `e` (19 × 3), `w` (19), `opp` (19): Gittervektoren, Gewichte, Gegenrichtungen.
/// * `forces`: je Schritt die Kraft auf den Körper (steps × 3, float64).
///
/// # Safety
/// Alle Zeiger müssen auf Felder der angegebenen Größe zeigen; `f` und `g` dürfen sich nicht überlappen.
#[no_mangle]
pub unsafe extern "C" fn wc_lbm_steps(
    nx: i64, ny: i64, nz: i64,
    f: *mut f32, g: *mut f32, solid: *const u8, inlet: *const f32,
    e: *const i32, w: *const f32, opp: *const i32,
    tau: f32, turbulence: f32, u0: f32,
    steps: i64, forces: *mut f64, threads: i64,
) -> i32 {
    if nx < 2 || ny < 1 || nz < 1 || steps < 0 || f.is_null() || g.is_null() {
        return 1;
    }
    let (nx, ny, nz) = (nx as usize, ny as usize, nz as usize);
    let mut lattice = Lattice {
        nx, ny, nz, cells: nx * ny * nz,
        ex: [0; Q], ey: [0; Q], ez: [0; Q], w: [0.0; Q], opp: [0; Q],
        tau, turbulence, u0, offset: [0; Q],
    };
    for i in 0..Q {
        lattice.ex[i] = *e.add(3 * i) as i64;
        lattice.ey[i] = *e.add(3 * i + 1) as i64;
        lattice.ez[i] = *e.add(3 * i + 2) as i64;
        lattice.w[i] = *w.add(i);
        lattice.opp[i] = *opp.add(i) as usize;
        lattice.offset[i] = ((lattice.ex[i] * ny as i64 + lattice.ey[i]) * nz as i64 + lattice.ez[i]) as isize;
    }
    let mut links = lattice.contacts(solid);
    let links_s = Shared(links.as_mut_ptr());
    let solid_cells: Vec<usize> = (0..lattice.cells).filter(|&cell| *solid.add(cell) != 0).collect();
    let lattice = &lattice;
    let parts = ranges(nx, threads.max(1) as usize);
    let solid_s = Shared(solid as *mut u8);
    let (mut current, mut spare) = (Shared(f), Shared(g));
    for step in 0..steps as usize {
        // Stoß und Strömen in einem Durchgang (jeder Thread seine Scheiben), Kräfte einsammeln
        let total = thread::scope(|scope| {
            let workers: Vec<_> = parts.iter().map(|&(x0, x1)| {
                let (cur, next) = (current, spare);
                scope.spawn(move || unsafe { lattice.collide_stream(cur, next, links_s, solid_s, x0, x1) })
            }).collect();
            workers.into_iter().fold([0.0f64; 3], |sum, worker| {
                let part = worker.join().unwrap_or([0.0; 3]);
                [sum[0] + part[0], sum[1] + part[1], sum[2] + part[2]]
            })
        });
        for k in 0..3 {
            *forces.add(3 * step + k) = total[k];
        }
        lattice.fix_up(spare.0, &solid_cells, inlet);
        std::mem::swap(&mut current, &mut spare);
    }
    // Ergebnis in `f` (nach ungerader Schrittzahl liegt es im Arbeitsspeicher)
    if current.0 != f {
        std::ptr::copy_nonoverlapping(current.0, f, Q * lattice.cells);
    }
    0
}

/// Fassung der Schnittstelle: Python prüft sie beim Laden (passt die Bibliothek nicht, gilt der numpy-Rückfall).
#[no_mangle]
pub extern "C" fn wc_version() -> i32 {
    1
}
