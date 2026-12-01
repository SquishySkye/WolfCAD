# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Fenster „Druckstatistik“: Kosten in einem wählbaren Zeitraum mit Aufstellung je Druck, Teil und Monat."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from PySide6.QtCore import QDate, QSettings, Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDateEdit, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout)

from ..printing import costs, moonraker, print_stats as ps
from .background import Background


def _euro(value: float) -> str:
    return f"{value:.2f} €".replace(".", ",")


def _decimal(value: float, digits: int = 1) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def _weight(grams: float) -> str:
    return f"{_decimal(grams / 1000, 2)} kg" if grams >= 1000 else f"{_decimal(grams, 0)} g"


class _Cell(QTableWidgetItem):
    """Tabellenzelle, die nach ihrem Wert sortiert und nicht nach dem Text („10,00 €“ stünde sonst vor „9,00 €“)."""

    def __init__(self, text: str, value, right: bool = True):
        super().__init__(text)
        self.value = value
        if right:
            self.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def __lt__(self, other) -> bool:
        return self.value < other.value if isinstance(other, _Cell) else super().__lt__(other)


class PrintStatsDialog(QDialog):
    """Nicht modal: Man kann nebenher weiterarbeiten. Die Werte stehen sofort aus der lokalen Ablage da, der Verlauf des
    Druckers kommt im Hintergrund dazu."""

    def __init__(self, host: str, settings: QSettings, default_price: float | None = None, default_density: float | None = None,
                 parent=None, port: int = moonraker.DEFAULT_PORT, cache: Path | None = None):
        super().__init__(parent)
        self.setWindowTitle("Druckstatistik")
        self.resize(980, 720)
        self._host, self._port, self._settings = host, port, settings
        self._cache = cache or ps.cache_path()
        self._jobs = ps.load_cache(self._cache)
        self._unusable = ps.load_marks(ps.marks_path(self._cache))     # vom Nutzer markierte Job-Kennungen
        self._shown: list[ps.Job] = []
        self._job: Background | None = None
        self._update_later = QTimer(self, singleShot=True, interval=250)
        self._update_later.timeout.connect(self.update_view)

        self.period = QComboBox()
        self.period.addItems(ps.PERIODS)
        self.first, self.last = QDateEdit(calendarPopup=True), QDateEdit(calendarPopup=True)
        for field in (self.first, self.last):
            field.setDisplayFormat("dd.MM.yyyy")
            field.setDate(QDate.currentDate())
        self.period.currentTextChanged.connect(self._period_chosen)
        self.first.dateChanged.connect(self._dates_changed)
        self.last.dateChanged.connect(self._dates_changed)
        range_row = QHBoxLayout()
        range_row.addWidget(QLabel("Zeitraum"))
        range_row.addWidget(self.period)
        range_row.addWidget(QLabel("von"))
        range_row.addWidget(self.first)
        range_row.addWidget(QLabel("bis"))
        range_row.addWidget(self.last)
        range_row.addStretch(1)
        self.refresh_button = QPushButton("Vom Drucker holen")
        self.refresh_button.clicked.connect(self.refresh)
        self.export_button = QPushButton("Als CSV speichern …")
        self.export_button.clicked.connect(self._export)
        range_row.addWidget(self.refresh_button)
        range_row.addWidget(self.export_button)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        font = self.summary.font()
        font.setPointSizeF(font.pointSizeF() * 1.25)
        self.summary.setFont(font)
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setObjectName("hint")

        self.jobs_table = self._table(["Datum", "Teil", "Status", "Dauer", "Filament", "Material", "Strom", "Gesamt", "Unbrauchbar"])
        self.jobs_table.horizontalHeaderItem(8).setToolTip("Häkchen setzen, wenn der Druck zwar fertig wurde, aber nichts taugt. "
                                                           "Die Kosten bleiben in der Summe und zählen zusätzlich als verloren.")
        self.jobs_table.itemChanged.connect(self._mark_changed)
        self.parts_table = self._table(["Teil", "Drucke", "davon verloren", "Dauer", "Filament", "Material", "Strom", "Gesamt"], 7)
        self.months_table = self._table(["Monat", "Drucke", "davon verloren", "Dauer", "Filament", "Material", "Strom", "Gesamt"])
        tabs = QTabWidget()
        tabs.addTab(self.jobs_table, "Jeder Druck")
        tabs.addTab(self.parts_table, "Je Teil")
        tabs.addTab(self.months_table, "Je Monat")

        layout = QVBoxLayout(self)
        layout.addLayout(range_row)
        layout.addWidget(self.summary)
        layout.addWidget(self.details)
        layout.addWidget(tabs, 1)
        layout.addWidget(self._rates_box(default_price, default_density))
        self.status = QLabel()
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self._period_chosen(self.period.currentText())
        self.refresh()

    def _table(self, headers: list[str], sort_column: int = 0) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        # Die Anfangsordnung festlegen: Sobald eine Tabelle sortierbar ist, ordnet Qt sie nach dieser Spalte um
        table.horizontalHeader().setSortIndicator(sort_column, Qt.SortOrder.DescendingOrder)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setResizeContentsPrecision(100)    # die Breite aus 100 Zeilen schätzen statt aus allen
        table.horizontalHeader().setSectionResizeMode(1 if headers[0] == "Datum" else 0, QHeaderView.ResizeMode.Stretch)
        return table

    def _rates_box(self, default_price: float | None, default_density: float | None) -> QGroupBox:
        """Preise. Strom teilt sich die Einstellung mit dem Kostenfeld des Druck-Reiters; Filamentpreis und Dichte starten mit
        den Werten des aktuellen Filamentprofils."""
        box = QGroupBox("Gerechnet mit (gilt für alle Drucke, der Drucker meldet das Material nicht)")
        grid = QGridLayout(box)

        def spin(key: str, default: float, low: float, high: float, decimals: int, suffix: str) -> QDoubleSpinBox:
            field = QDoubleSpinBox()
            field.setRange(low, high)
            field.setDecimals(decimals)
            field.setSuffix(suffix)
            field.setValue(self._settings.value(key, default, type=float))
            field.valueChanged.connect(lambda value, name=key: self._rate_changed(name, value))
            return field

        self.rate_price = spin("druck/statistik_preis", default_price or ps.Rates.price_kg, 0.0, 1000.0, 2, " €/kg")
        self.rate_density = spin("druck/statistik_dichte", default_density or ps.Rates.density, 0.5, 8.0, 2, " g/cm³")
        self.rate_diameter = spin("druck/statistik_durchmesser", ps.Rates.diameter, 1.0, 3.5, 2, " mm")
        self.rate_power = spin("druck/kosten_leistung", costs.DEFAULT_POWER_W, 1.0, 5000.0, 0, " W")
        self.rate_kwh = spin("druck/kosten_strompreis", costs.DEFAULT_PRICE_KWH, 0.0, 5.0, 3, " €/kWh")
        for column, (label, field) in enumerate((("Filament", self.rate_price), ("Dichte", self.rate_density),
                                                 ("Durchmesser", self.rate_diameter), ("Drucker", self.rate_power),
                                                 ("Strom", self.rate_kwh))):
            form = QFormLayout()
            form.addRow(label, field)
            grid.addLayout(form, 0, column)
        return box

    def rates(self) -> ps.Rates:
        return ps.Rates(self.rate_price.value(), self.rate_density.value(), self.rate_diameter.value(), self.rate_power.value(),
                        self.rate_kwh.value())

    def _rate_changed(self, key: str, value: float) -> None:
        """Beim Tippen ändert jede Ziffer den Wert: Erst neu rechnen, wenn kurz nichts mehr kommt."""
        self._settings.setValue(key, value)
        self._update_later.start()

    # --- Zeitraum -----------------------------------------------------------------------------------------------------

    def _period_chosen(self, name: str) -> None:
        """Ein vorgegebener Zeitraum sperrt die Datumsfelder und trägt seine Grenzen ein; „Eigener Zeitraum“ gibt sie frei."""
        custom = name == "Eigener Zeitraum"
        self.first.setEnabled(custom)
        self.last.setEnabled(custom)
        limits = ps.period_range(name, date.today())
        if limits is not None:
            for field, day in zip((self.first, self.last), limits):
                field.blockSignals(True)
                field.setDate(QDate(day.year, day.month, day.day))
                field.blockSignals(False)
        self.update_view()

    def _dates_changed(self) -> None:
        self.update_view()

    def _limits(self) -> tuple[date | None, date | None]:
        name = self.period.currentText()
        if name == "Alles":
            return None, None
        return self.first.date().toPython(), self.last.date().toPython()

    # --- Anzeige ------------------------------------------------------------------------------------------------------

    def update_view(self) -> None:
        if not hasattr(self, "rate_kwh") or not hasattr(self, "status"):
            return              # noch im Aufbau: Die Felder lösen beim Füllen schon Signale aus
        first, last = self._limits()
        if first is not None and last is not None and first > last:
            self.summary.setText("„von“ liegt nach „bis“.")
            self._shown = []
        else:
            self._shown = ps.select(self._jobs.values(), first, last)
        rates = self.rates()
        whole = ps.total(self._shown, rates, self._unusable)
        if not self._shown:
            if not (first and last and first > last):
                self.summary.setText("In diesem Zeitraum gab es keine Drucke.")
            self.details.setText("")
        else:
            self.summary.setText(f"<b>{_euro(whole.total)}</b> für {whole.prints} Drucke: Material {_euro(whole.material)}, "
                                 f"Strom {_euro(whole.electricity)}")
            parts = ([f"{whole.failed} nicht fertig geworden"] if whole.failed else []) + (
                [f"{whole.unusable} unbrauchbar"] if whole.unusable else [])
            lost = f"; {' und '.join(parts)}, verloren: {_euro(whole.wasted)}" if parts else ""
            self.details.setText(f"{_weight(whole.grams)} Filament, {_decimal(whole.hours, 0)} Stunden, "
                                 f"{_decimal(whole.kwh, 1)} kWh{lost}")
        self._fill_jobs(rates)
        self._fill_groups(self.parts_table, ps.by_part(self._shown, rates, self._unusable))
        self._fill_groups(self.months_table, ps.by_month(self._shown, rates, self._unusable))
        self.export_button.setEnabled(bool(self._shown))

    def _fill_rows(self, table: QTableWidget, rows: list[list]) -> None:
        """Trägt alle Zeilen auf einmal ein. Während des Füllens ruhen Sortierung (Zeilen sprängen sonst, und Zellen landeten in
        der falschen Zeile), Zeichnen und die automatische Spaltenbreite: Sie vermisst sonst nach jeder einzelnen Zelle die
        ganze Spalte, was bei 747 Drucken das Fenster über eine Minute blockierte."""
        header = table.horizontalHeader()
        modes = [header.sectionResizeMode(column) for column in range(table.columnCount())]
        position = table.verticalScrollBar().value()
        table.setUpdatesEnabled(False)
        table.setSortingEnabled(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        table.setRowCount(0)
        table.setRowCount(len(rows))
        for row, cells in enumerate(rows):
            for column, cell in enumerate(cells):
                table.setItem(row, column, cell)
        table.setSortingEnabled(True)
        for column, mode in enumerate(modes):
            header.setSectionResizeMode(column, mode)
        table.verticalScrollBar().setValue(position)     # ein geändertes Häkchen soll die Liste nicht nach oben springen lassen
        table.setUpdatesEnabled(True)

    def _fill_jobs(self, rates: ps.Rates) -> None:
        rows = []
        for job in self._shown:
            cost = ps.cost_of(job, rates)
            rows.append([_Cell(job.day.strftime("%d.%m.%Y"), job.start, False), _Cell(job.name, job.name.lower(), False),
                         _Cell(ps.STATUS_TEXT.get(job.status, job.status), job.status, False),
                         _Cell(f"{_decimal(cost.hours)} h", cost.hours), _Cell(_weight(cost.grams), cost.grams),
                         _Cell(_euro(cost.material), cost.material), _Cell(_euro(cost.electricity), cost.electricity),
                         _Cell(_euro(cost.total), cost.total), self._mark_cell(job)])
        # Beim Füllen entstehen keine Änderungen des Nutzers: Sonst liefe _mark_changed für jede neue Zeile
        self.jobs_table.blockSignals(True)
        self._fill_rows(self.jobs_table, rows)
        self.jobs_table.blockSignals(False)

    def _mark_cell(self, job: ps.Job) -> _Cell:
        """Ankreuzfeld „Unbrauchbar“; nur fertige Drucke haben eins, misslungene zählen ohnehin als verloren."""
        marked = job.job_id in self._unusable
        cell = _Cell("", (marked, job.start), False)
        cell.setData(Qt.ItemDataRole.UserRole, job.job_id)
        if job.status == ps.FINE_STATUS:
            cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            cell.setCheckState(Qt.CheckState.Checked if marked else Qt.CheckState.Unchecked)
        else:
            cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        return cell

    def _mark_changed(self, cell: QTableWidgetItem) -> None:
        """Häkchen gesetzt oder entfernt: sofort merken und neu rechnen. Erst nach dem Ereignis neu aufbauen, weil Qt die
        Zelle danach noch braucht, die ein Neuaufbau sofort löschen würde."""
        job_id = cell.data(Qt.ItemDataRole.UserRole)
        if job_id is None or not cell.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            return
        marked = cell.checkState() == Qt.CheckState.Checked
        if marked == (job_id in self._unusable):
            return
        (self._unusable.add if marked else self._unusable.discard)(job_id)
        try:
            ps.save_marks(ps.marks_path(self._cache), self._unusable)
        except OSError as error:
            self.status.setText(f"Markierung konnte nicht gespeichert werden: {error}")
        QTimer.singleShot(0, self.update_view)

    def _fill_groups(self, table: QTableWidget, groups: list[ps.Group]) -> None:
        self._fill_rows(table, [[_Cell(group.label, group.label.lower(), False), _Cell(str(group.prints), group.prints),
                                 _Cell(str(group.failed + group.unusable), group.failed + group.unusable),
                                 _Cell(f"{_decimal(group.hours)} h", group.hours),
                                 _Cell(_weight(group.grams), group.grams), _Cell(_euro(group.material), group.material),
                                 _Cell(_euro(group.electricity), group.electricity), _Cell(_euro(group.total), group.total)]
                                for group in groups])

    # --- Drucker ------------------------------------------------------------------------------------------------------

    def refresh(self) -> None:
        """Holt neue Einträge im Hintergrund (nur lesend). Ohne Drucker bleibt die lokale Ablage."""
        if not self._host:
            self.status.setText("Keine Druckeradresse eingetragen (Druck-Reiter → Drucker). Gezeigt wird, was schon gemerkt ist.")
            self.update_view()
            return
        if self._job is not None:
            return
        job = Background(self)
        self._job = job
        self.refresh_button.setEnabled(False)
        self.status.setText(f"Hole den Verlauf von {self._host} …")
        known = dict(self._jobs)
        client = moonraker.Moonraker(self._host, self._port)
        job.progress.connect(self._on_progress)
        job.finished.connect(self._on_fetched)
        job.failed.connect(self._on_failed)
        job.start(lambda: ps.fetch_jobs(client, known, lambda done, count: job.progress.emit((done, count)), job.cancelled))

    def _on_progress(self, update: tuple) -> None:
        self.status.setText(f"Hole den Verlauf von {self._host}: {update[0]} von {update[1]} …")

    def _on_fetched(self, jobs: dict) -> None:
        self._job = None
        self.refresh_button.setEnabled(True)
        self._jobs = jobs
        try:
            ps.save_cache(self._cache, jobs)
            note = ""
        except OSError as error:
            note = f" Merken ging nicht: {error}"
        self.status.setText(f"{len(jobs)} Einträge im Verlauf, Stand jetzt. Ein laufender Druck zählt erst, wenn er fertig ist.{note}")
        self.update_view()

    def _on_failed(self, message: str) -> None:
        self._job = None
        self.refresh_button.setEnabled(True)
        self.status.setText(f"{message} Gezeigt wird, was schon gemerkt ist ({len(self._jobs)} Einträge).")
        self.update_view()

    def done(self, result: int) -> None:
        if self._job is not None:
            self._job.cancel()
            self._job = None
        super().done(result)

    def _export(self) -> None:
        path, _chosen = QFileDialog.getSaveFileName(self, "Aufstellung speichern", "Druckkosten.csv", "CSV (*.csv)")
        if path:
            self.write_csv(path)

    def write_csv(self, path: str) -> None:
        try:
            # Mit Kennung am Anfang erkennt Excel die Umlaute und das €-Zeichen
            Path(path).write_text(ps.csv_text(self._shown, self.rates(), self._unusable), encoding="utf-8-sig", newline="")
        except OSError as error:
            QMessageBox.warning(self, "Aufstellung speichern", str(error))
