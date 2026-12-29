// GENERATED from services/register/app/repositories/folders.py (folders.template()).
// Do not edit by hand: the Register's tests fail when this copy differs from it.
// Regenerate: python -m app.repositories.folders > this file (see that module).
export const FOLDER_TEMPLATE = {
 "tops": [
  {
   "key": "cpi",
   "title": "Customer Provided Info",
   "children": [
    {
     "title": "Company Record",
     "children": [
      {
       "code": "kyc_borrower",
       "title": "Borrower KYC",
       "examples": "PAN, COI, MOA, AOA, GST registration, Udyam and dated shareholding.",
       "by": null,
       "rows": [
        {
         "k": "coi",
         "n": "Certificate of Incorporation",
         "req": true
        },
        {
         "k": "moa",
         "n": "MOA & AOA",
         "req": true
        },
        {
         "k": "pan",
         "n": "Company PAN",
         "req": true
        },
        {
         "k": "gst",
         "n": "GST Registration",
         "req": true
        },
        {
         "k": "shp",
         "n": "Shareholding pattern",
         "req": true
        },
        {
         "k": "cibc",
         "n": "CIBIL consent letter",
         "req": true
        }
       ]
      },
      {
       "code": "kyc_guarantor",
       "title": "Guarantor KYC",
       "examples": "PAN, incorporation documents, registration and shareholding.",
       "by": null,
       "rows": []
      },
      {
       "code": "kyc_promoter",
       "title": "Promoter KYC",
       "examples": "PAN, Aadhaar, passport, net worth certificate and bureau consent.",
       "by": "person",
       "rows": [
        {
         "k": "dirkyc",
         "n": "Promoter / Director KYC",
         "req": true
        },
        {
         "k": "pnw",
         "n": "Promoter net worth statements",
         "req": false
        },
        {
         "k": "pitr",
         "n": "Promoter ITRs",
         "req": false
        }
       ]
      },
      {
       "code": "biz_profile",
       "title": "Business Profile",
       "examples": "Company profile, business model, corporate deck and management background.",
       "by": null,
       "rows": [
        {
         "k": "profile",
         "n": "Company profile / deck",
         "req": false
        }
       ]
      }
     ]
    },
    {
     "title": "Business Data",
     "by": "fy",
     "children": [
      {
       "code": "fin_stmt",
       "title": "Financial Statements",
       "examples": "Audited and provisional accounts, audit report, notes, customer CMA and projections.",
       "by": "fy",
       "rows": [
        {
         "k": "af3",
         "n": "Audited financials — last 3 FYs",
         "req": true
        },
        {
         "k": "prov",
         "n": "Provisional financials — current FY",
         "req": true
        },
        {
         "k": "itr",
         "n": "ITR acknowledgements — 3 years",
         "req": true
        },
        {
         "k": "cma",
         "n": "Projections / CMA data",
         "req": true
        },
        {
         "k": "stat",
         "n": "Statutory dues confirmation",
         "req": false
        }
       ]
      },
      {
       "title": "Debt Profile & Sanction Letters",
       "children": [
        {
         "code": "debt_profile",
         "title": "Debt Profile",
         "examples": "Lender-wise sanctioned limits and outstanding balances as of the reporting date.",
         "by": "fy",
         "rows": [
          {
           "k": "soa",
           "n": "Loan outstanding / SOA",
           "req": true
          },
          {
           "k": "rtr",
           "n": "Repayment track record",
           "req": false
          }
         ]
        },
        {
         "code": "debt_sanction",
         "title": "Sanction Letters",
         "examples": "Existing lender sanctions, renewals and amendments.",
         "by": "fy",
         "rows": [
          {
           "k": "sanc",
           "n": "Existing loan sanction letters",
           "req": true
          }
         ]
        }
       ]
      },
      {
       "code": "proj_docs",
       "title": "Project Documents & Agreements",
       "examples": "DPR, PPA, EPC agreements and purchase orders.",
       "by": "fy",
       "rows": [
        {
         "k": "dpr",
         "n": "Project report / DPR",
         "req": true
        },
        {
         "k": "ppa",
         "n": "PPA / offtake agreement",
         "req": false
        },
        {
         "k": "land",
         "n": "Land documents",
         "req": false
        },
        {
         "k": "env",
         "n": "Environmental clearances",
         "req": false
        },
        {
         "k": "security",
         "n": "Security documents / valuations",
         "req": false
        }
       ]
      },
      {
       "title": "Operational Data",
       "children": [
        {
         "code": "op_stock",
         "title": "Stock Statements",
         "examples": "Monthly statements and debtor ageing.",
         "by": "fy",
         "rows": [
          {
           "k": "stock",
           "n": "Stock statements",
           "req": false
          }
         ]
        },
        {
         "code": "op_bank",
         "title": "Bank Statements",
         "examples": "Monthly bank statements by bank and account.",
         "by": "fy",
         "rows": [
          {
           "k": "bs12",
           "n": "Bank statements — 12 months",
           "req": true
          }
         ]
        },
        {
         "code": "op_gst",
         "title": "GST Statements",
         "examples": "GSTR-1, GSTR-3B and annual returns for the period.",
         "by": "fy",
         "rows": [
          {
           "k": "gstr",
           "n": "GST returns — 12 months",
           "req": true
          }
         ]
        },
        {
         "code": "op_supcust",
         "title": "Supplier & Customer Data",
         "examples": "Buyer and supplier lists, concentrations and reference contacts.",
         "by": "fy",
         "rows": [
          {
           "k": "cust",
           "n": "Customers and suppliers",
           "req": false
          }
         ]
        },
        {
         "code": "op_orders",
         "title": "Order Book",
         "examples": "Dated order book, pending execution and customer-wise orders.",
         "by": "fy",
         "rows": [
          {
           "k": "orders",
           "n": "Work orders / LOAs / POs",
           "req": false
          }
         ]
        }
       ]
      },
      {
       "code": "cust_corr",
       "title": "Customer Clarifications & Correspondence",
       "examples": "Customer explanations, emails and WhatsApp messages by date and subject.",
       "by": "fy",
       "rows": []
      }
     ]
    }
   ]
  },
  {
   "key": "intel",
   "title": "Evam Intelligence",
   "children": [
    {
     "code": "in_vox",
     "title": "VOX",
     "examples": "Dated voice notes, meeting transcripts and company-specific extracts.",
     "by": null,
     "rows": []
    },
    {
     "code": "in_pulse",
     "title": "PULSE",
     "examples": "Dated company alerts with original article or source link.",
     "by": null,
     "rows": []
    },
    {
     "code": "in_probe",
     "title": "Probe",
     "examples": "Company reports and registry extracts, by report date.",
     "by": null,
     "rows": []
    },
    {
     "code": "in_scoreme",
     "title": "ScoreMe",
     "examples": "Bank and GST analysis generated by the vendor.",
     "by": null,
     "rows": []
    },
    {
     "code": "in_bureau",
     "title": "Bureau reports",
     "examples": "Company and individual bureau reports.",
     "by": null,
     "rows": [
      {
       "k": "pcibil",
       "n": "Promoter CIBIL / bureau",
       "req": false
      }
     ]
    },
    {
     "code": "in_lender",
     "title": "Lender & market inputs",
     "examples": "Direct bank offers, lender queries, buyer bids, market feedback and references.",
     "by": null,
     "rows": [
      {
       "k": "ts",
       "n": "Term sheet",
       "req": false
      }
     ]
    },
    {
     "code": "in_other",
     "title": "Other independent reports",
     "examples": "Technical diligence, valuations and independent legal opinions.",
     "by": null,
     "rows": []
    },
    {
     "title": "Cipher",
     "children": [
      {
       "code": "cipher_cam",
       "title": "CAM",
       "examples": "Credit appraisal memos PRISM drafted.",
       "by": null,
       "rows": []
      },
      {
       "code": "cipher_irg",
       "title": "IRG",
       "examples": "Risk grades (the IRG) PRISM produced, version by version.",
       "by": null,
       "rows": []
      },
      {
       "code": "cipher_chitti",
       "title": "Chitti",
       "examples": "Answers and notes saved from Chitti.",
       "by": null,
       "rows": []
      }
     ]
    }
   ]
  },
  {
   "key": "work",
   "title": "Evam Workings",
   "by": "product",
   "products": [
    {
     "kind": "Lending",
     "title": "Lending",
     "children": [
      {
       "code": "lend_work",
       "title": "Analyst Workings",
       "examples": "Calculations, draft CAMs, working spreads, review comments and in-principle approval records.",
       "by": "product",
       "rows": [
        {
         "k": "spreads",
         "n": "Spreads / financial model",
         "req": false
        },
        {
         "k": "bsa",
         "n": "Bank statement analysis",
         "req": false
        },
        {
         "k": "gsta",
         "n": "GST analysis",
         "req": false
        },
        {
         "k": "camdoc",
         "n": "CAM (draft)",
         "req": false
        },
        {
         "k": "capprove",
         "n": "Credit approvals",
         "req": false
        }
       ]
      },
      {
       "code": "lend_final",
       "title": "Final Sanction Letter & CAM & Spreads",
       "examples": "Issued Evam sanction letter, approved CAM and the final spreads supporting the decision.",
       "by": "product",
       "rows": [
        {
         "k": "fsanc",
         "n": "Sanction letter (this facility)",
         "req": false
        }
       ]
      },
      {
       "code": "lend_agmt",
       "title": "Agreements, CP/CS & Disbursement",
       "examples": "Signed facility agreements, CP / CS compliance and disbursement proofs.",
       "by": "product",
       "rows": [
        {
         "k": "agmt",
         "n": "Signed facility agreements",
         "req": false
        },
        {
         "k": "cpcs",
         "n": "CP / CS compliance",
         "req": false
        },
        {
         "k": "disb",
         "n": "Disbursement proofs",
         "req": false
        }
       ]
      },
      {
       "code": "lend_monitor",
       "title": "Monitoring & Collections",
       "examples": "Covenant and compliance certificates, repayment and collection records.",
       "by": "product",
       "rows": [
        {
         "k": "cov",
         "n": "Covenant / compliance certificates",
         "req": false
        },
        {
         "k": "collect",
         "n": "Repayment / collection records",
         "req": false
        }
       ]
      }
     ]
    },
    {
     "kind": "Syndication",
     "title": "Syndication",
     "children": [
      {
       "code": "syn_work",
       "title": "Analyst Workings",
       "examples": "Financial analysis and debt sizing.",
       "by": "product",
       "rows": []
      },
      {
       "code": "syn_nda",
       "title": "NDA & Mandate",
       "examples": "Signed mandate and confidentiality documents.",
       "by": "product",
       "rows": [
        {
         "k": "mand",
         "n": "Mandate letter",
         "req": true
        }
       ]
      },
      {
       "code": "syn_im",
       "title": "IM & Presentations",
       "examples": "Information memorandum and pitch material.",
       "by": "product",
       "rows": [
        {
         "k": "im",
         "n": "Information Memorandum",
         "req": false
        }
       ]
      },
      {
       "code": "syn_subm",
       "title": "Lender-wise Submissions",
       "examples": "Exact dated packs shared with each lender.",
       "by": "product",
       "rows": []
      },
      {
       "code": "syn_query",
       "title": "Queries & Responses",
       "examples": "Lender queries and the replies sent by Evam.",
       "by": "product",
       "rows": [
        {
         "k": "cquery",
         "n": "Credit queries and responses",
         "req": false
        }
       ]
      }
     ]
    },
    {
     "kind": "AssetMonetisation",
     "title": "Asset Monetisation",
     "children": [
      {
       "code": "am_dd",
       "title": "Due Diligence Docs",
       "examples": "Diligence material and working papers.",
       "by": "product",
       "rows": []
      },
      {
       "code": "am_nda",
       "title": "NDA & Mandate",
       "examples": "Engagement and confidentiality agreements.",
       "by": "product",
       "rows": []
      },
      {
       "code": "am_teaser",
       "title": "Teaser & IM",
       "examples": "Teaser and information memorandum.",
       "by": "product",
       "rows": []
      },
      {
       "code": "am_nbo",
       "title": "NBOs",
       "examples": "Non-binding offers by buyer and date.",
       "by": "product",
       "rows": []
      },
      {
       "code": "am_binding",
       "title": "Binding Offers",
       "examples": "Binding offers by buyer and date.",
       "by": "product",
       "rows": []
      }
     ]
    }
   ]
  }
 ],
 "unsorted": {
  "key": "unsorted",
  "title": "To be sorted",
  "children": [
   {
    "code": "From email",
    "title": "From e-mail"
   },
   {
    "code": "From Drive",
    "title": "From Drive"
   }
  ]
 },
 "other": {
  "key": "other",
  "title": "Other folders"
 },
 "old": {
  "bank": "debt_profile",
  "cam": "lend_work",
  "corr": "cust_corr",
  "deal": "syn_subm",
  "fin": "fin_stmt",
  "kyc": "kyc_borrower",
  "meet": "in_vox",
  "monitor": "lend_monitor",
  "ops": "biz_profile",
  "proj": "proj_docs",
  "prom": "kyc_promoter",
  "sanc_disb": "lend_agmt",
  "work": "lend_work"
 }
} as const;
