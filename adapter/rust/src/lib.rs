//! Streaming validation and normalization of one (credit, payment_plan) pair.
//! Only loan ids and installment keys are kept in memory.
use pyo3::{exceptions::PyIOError, prelude::*};
use serde_json::json;
use std::collections::{hash_map::RandomState, BTreeMap, HashSet};
use std::hash::BuildHasher;
use std::error::Error;

const MAX_ERRORS: usize = 500;

#[derive(Default)]
struct Report {
    rows: BTreeMap<&'static str, u64>,
    error_count: u64,
    errors: Vec<serde_json::Value>,
    warnings: BTreeMap<&'static str, u64>,
}

impl Report {
    fn error(&mut self, file: &str, row: u64, field: &str, message: &str) {
        self.error_count += 1;
        if self.errors.len() < MAX_ERRORS {
            self.errors.push(json!({"file": file, "row": row, "field": field, "message": message}));
        }
    }
    fn warn(&mut self, what: &'static str) {
        *self.warnings.entry(what).or_insert(0) += 1;
    }
}

/// YYYYMMDD, YYYY-MM-DD or DD.MM.YYYY -> YYYY-MM-DD
fn date(v: &str) -> Option<String> {
    if !v.is_ascii() {
        return None;
    }
    let b = v.as_bytes();
    let (y, m, d) = match v.len() {
        8 => (&v[0..4], &v[4..6], &v[6..8]),
        10 if b[4] == b'-' && b[7] == b'-' => (&v[0..4], &v[5..7], &v[8..10]),
        10 if b[2] == b'.' && b[5] == b'.' => (&v[6..10], &v[3..5], &v[0..2]),
        _ => return None,
    };
    if ![y, m, d].iter().all(|s| s.bytes().all(|c| c.is_ascii_digit())) {
        return None;
    }
    let (yn, mn, dn): (u32, u32, u32) = (y.parse().ok()?, m.parse().ok()?, d.parse().ok()?);
    let leap = yn % 4 == 0 && (yn % 100 != 0 || yn % 400 == 0);
    let last = match mn {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => 28 + leap as u32,
        _ => return None,
    };
    (yn >= 1900 && dn >= 1 && dn <= last).then(|| format!("{y}-{m}-{d}"))
}

fn number(v: &str) -> Option<f64> {
    v.replace(',', ".").parse::<f64>().ok().filter(|x| x.is_finite())
}

/// "18.5%", "1850 bps" or a bare number -> decimal fraction.
/// The bank files write bare rates in percent (15.14, 1.94), so bare values >= 1
/// are percent and values below 1 are already decimal (0.185).
fn rate(v: &str) -> Option<f64> {
    let s = v.trim().to_lowercase();
    let x = if let Some(p) = s.strip_suffix('%') {
        number(p.trim())? / 100.0
    } else if let Some(p) = s.strip_suffix("bps") {
        number(p.trim())? / 10_000.0
    } else {
        let n = number(&s)?;
        if n >= 1.0 { n / 100.0 } else { n }
    };
    (0.0..=10.0).contains(&x).then_some(x)
}

fn category(field: &str, v: &str) -> Option<&'static str> {
    let s = v.trim().to_lowercase();
    match field {
        "loan_status_code" | "loan_status_flag" | "installment_status" => match s.as_str() {
            "a" | "aktif" | "active" | "open" => Some("A"),
            "k" | "kapalı" | "kapali" | "paid" | "closed" => Some("K"),
            _ => None,
        },
        "insurance_included" => match s.as_str() {
            "e" | "evet" | "yes" | "y" => Some("Y"),
            "h" | "hayır" | "hayir" | "no" | "n" => Some("N"),
            _ => None,
        },
        _ => None,
    }
}

fn category_values(field: &str) -> Option<&'static [&'static str]> {
    match field {
        "loan_status_code" | "loan_status_flag" | "installment_status" => Some(&["A", "K"]),
        "insurance_included" => Some(&["Y", "N"]),
        _ => None,
    }
}

#[pyfunction]
fn normalize_category_value(field: &str, value: &str) -> Option<String> {
    category(field, value).map(str::to_string)
}

#[pyfunction]
fn category_values_for_field(field: &str) -> Option<Vec<String>> {
    category_values(field).map(|values| values.iter().map(|value| value.to_string()).collect())
}

const REQUIRED: &[&str] = &[
    "loan_account_number", "customer_id", "original_loan_amount", "outstanding_principal_balance",
    "loan_start_date", "loan_status_code", "installment_number", "scheduled_payment_date",
    "installment_amount", "installment_status",
];
const COUNTS: &[&str] = &[
    "days_past_due", "total_installment_count", "outstanding_installment_count",
    "paid_installment_count", "installment_number", "grace_period_months",
];

fn clean(field: &str, v: &str) -> Result<String, &'static str> {
    if v.is_empty() {
        return if REQUIRED.contains(&field) { Err("required value is missing") } else { Ok(String::new()) };
    }
    if field.ends_with("_date") {
        date(v).ok_or("invalid date")
    } else if field.ends_with("_rate") {
        rate(v).map(|x| format!("{x:.6}")).ok_or("invalid rate")
    } else if matches!(field, "loan_status_code" | "loan_status_flag" | "installment_status" | "insurance_included") {
        category(field, v).map(String::from).ok_or("unknown category")
    } else if COUNTS.contains(&field) {
        v.parse::<u32>().map(|x| x.to_string()).map_err(|_| "must be a whole number >= 0")
    } else if field.ends_with("_amount") || field.ends_with("_component")
        || field.starts_with("remaining_") || field == "outstanding_principal_balance"
    {
        match number(v) {
            Some(x) if x >= 0.0 => Ok(v.replace(',', ".")),
            _ => Err("must be a number >= 0"),
        }
    } else if field == "default_probability" {
        match number(v) {
            Some(x) if (0.0..=1.0).contains(&x) => Ok(x.to_string()),
            _ => Err("must be between 0 and 1"),
        }
    } else {
        Ok(v.to_string())
    }
}

fn process(
    file: &'static str,
    input: &str,
    output: &str,
    loans: &mut HashSet<String>,
    report: &mut Report,
) -> Result<(), Box<dyn Error>> {
    let is_credit = file == "credit"; // That decides which columns are required and which row-level checks to run.
    let first = {
        use std::io::BufRead;
        let mut line = String::new();
        std::io::BufReader::new(std::fs::File::open(input)?).read_line(&mut line)?;
        line
    };
    let delimiter = if first.matches(';').count() > first.matches(',').count() { b';' } else { b',' };
    let mut reader = csv::ReaderBuilder::new().delimiter(delimiter).from_path(input)?;
    let header: Vec<String> = reader
        .headers()?
        .iter()
        .map(|h| h.trim_start_matches('\u{feff}').trim().to_string())
        .collect();

    let needed: &[&str] = if is_credit {
        &["loan_account_number", "customer_id", "original_loan_amount",
          "outstanding_principal_balance", "loan_start_date", "loan_status_code"] //Check required columns.
    } else {
        &["loan_account_number", "installment_number", "scheduled_payment_date",
          "installment_amount", "installment_status"]
    };
    for name in needed {
        if !header.iter().any(|h| h == name) {
            report.error(file, 1, name, "required column is missing");
        }
    }
// If any required columns are missing, an error is reported for each missing column.
    let mut writer = csv::Writer::from_path(output)?;
    writer.write_record(&header)?;
    let mut installments: HashSet<u64> = HashSet::new();
    let hasher = RandomState::new();
    let mut rows = 0;
    for (i, record) in reader.records().enumerate() {
        let row = i as u64 + 2;
        rows += 1;
        let record = match record {
            Ok(r) => r,
            Err(_) => {
                report.error(file, row, "", "malformed row (column count or encoding)");
                continue;
            }
        };
        let mut out = Vec::with_capacity(header.len());
        for (name, raw) in header.iter().zip(record.iter()) {
            match clean(name, raw.trim()) { // each cell is called
                Ok(v) => out.push(v),
                Err(message) => {
                    report.error(file, row, name, message);
                    out.push(String::new());
                }
            }
        }// Each row is processed and cleaned, errors are reported, and the cleaned values are collected in `out`.
        let get = |name: &str| header.iter().position(|h| h == name).map(|p| out[p].as_str()).unwrap_or("");
        let id = get("loan_account_number");
        if is_credit {
            if !id.is_empty() && !loans.insert(id.to_string()) {
                report.error(file, row, "loan_account_number", "duplicate loan"); // Each loan_account_number must be unique in the credit file.
            }
            let amount = |n: &str| get(n).parse::<f64>().unwrap_or(0.0);
            if amount("outstanding_principal_balance") > amount("original_loan_amount") {
                report.warn("balance exceeds original amount"); //send warnings 
            }
            let count = |n: &str| get(n).parse::<u32>().unwrap_or(0);
            if count("total_installment_count")
                != count("outstanding_installment_count") + count("paid_installment_count")
            {
                report.warn("installment counts do not add up");
            }
        } else { // payment_plan file
            if !id.is_empty() && !loans.contains(id) {
                report.error(file, row, "loan_account_number", "payment has no matching loan");
            }
            if !installments.insert(BuildHasher::hash_one(&hasher, (id, get("installment_number")))) {
                report.error(file, row, "installment_number", "duplicate installment");
            }
            let parts: f64 = ["principal_component", "interest_component", "kkdf_component", "bsmv_component"]
                .iter()
                .map(|n| get(n).parse::<f64>().unwrap_or(0.0))
                .sum();
            let total = get("installment_amount").parse::<f64>().unwrap_or(0.0);
            if (parts - total).abs() > f64::max(20.0, parts * 0.001) {
                report.warn("installment amount differs from sum of components");
            }
        }
        writer.write_record(&out)?;
    }
    writer.flush()?;
    if rows == 0 {
        report.error(file, 1, "", "file has no data rows");
    }
    report.rows.insert(file, rows);
    Ok(())
}

/// Returns a JSON report. The caller loads the outputs only if "valid" is true.
#[pyfunction]
fn validate_dataset(py: Python<'_>, credit: String, plan: String, credit_out: String, plan_out: String) -> PyResult<String> {
    py.allow_threads(move || {
        let (mut report, mut loans) = (Report::default(), HashSet::new());
        process("credit", &credit, &credit_out, &mut loans, &mut report)
            .and_then(|_| process("payment_plan", &plan, &plan_out, &mut loans, &mut report))
            .map_err(|e| e.to_string())?;
        Ok::<_, String>(json!({
            "valid": report.error_count == 0,
            "rows": report.rows,
            "error_count": report.error_count,
            "errors": report.errors,
            "warnings": report.warnings,
        })
        .to_string())
    })
    .map_err(PyIOError::new_err)
}

#[pymodule]
fn loan_engine(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(validate_dataset, m)?)?;
    m.add_function(wrap_pyfunction!(normalize_category_value, m)?)?;
    m.add_function(wrap_pyfunction!(category_values_for_field, m)?)
}
