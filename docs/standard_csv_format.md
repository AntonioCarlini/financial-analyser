# Standard transaction CSV format

Revision: `txn-1`

This is the CSV that converters write and `flow_analyser` reads (for Lloyds, Amex, Capital One and NatWest). It is a specification for `standard_csv.py`, which reads and writes it.

One row is one movement in one account, in money or coin. Holdings, valuations and period totals are outside this format.

## File rules

- UTF-8 (readers accept a byte-order mark), comma separated, standard CSV quoting.
- The first line is the header: every column below, in the order given.
- Every row has the same `revision`.
- Dates are `YYYY-MM-DD`. When `time` has a value, `date` and `time` are both UTC.
- Numbers are plain decimals: no currency symbols or thousands separators, and no
  rounding of the source's precision.

## Empty values

| Field contains | Meaning                                                |
| -------------- | ------------------------------------------------------ |
| a value        | known                                                  |
| blank          | the converter supports it, but not known for this row  |
| `-`            | the converter cannot supply it; the same on every row  |

A lone `-` is the marker. `-4.50` is an ordinary negative number.

Columns marked "Value required: yes" are never blank or `-`.
Readers must not treat blank or `-` as zero.

## Mandatory columns

| Column             | Value required | Meaning                                                         |
| ------------------ | -------------- | --------------------------------------------------------------- |
| `revision`         | yes            | Format revision: `txn-1`                                        |
| `transaction_date` | no             | Date it actually happened                                       |
| `date`             | yes            | Date booked or posted to the account                            |
| `time`             | no             | Time booked, `HH:MM:SS` UTC                                     |
| `statement_date`   | no             | Date of the source statement                                    |
| `source`           | yes            | Provider and document type                                      |
| `account_type`     | yes            | `current`, `savings`, `card`, `gia`, `isa`, `pension`, `crypto` |
| `account_ref`      | yes            | Account number or provider reference                            |
| `seq`              | yes            | Row order in the file, from 1, oldest first                     |
| `kind`             | yes            | Normalised type (see below)                                     |
| `description`      | yes            | Source's description                                            |
| `amount`           | yes            | Signed change to the balance                                    |
| `currency`         | yes            | Currency or coin of `amount`: `GBP`, `USD`, `BTC`               |

## Likely data

### Account and transaction

| Column         | Value required | Meaning                           |
| -------------- | -------------- | --------------------------------- |
| `sort_code`    | no             | UK sort code                      |
| `card_holder`  | no             | Who used the card                 |
| `type`         | no             | Source's own type wording or code |
| `balance`      | no             | Balance after this row            |
| `location`     | no             | Town or merchant address          |
| `counterparty` | no             | Other party or portfolio          |
| `external_id`  | no             | Source's own transaction ID       |
| `group_id`     | no             | Links rows that form one event    |
| `source_file`  | no             | Input file name                   |
| `source_line`  | no             | Row in the input file; header is 1 |

### Foreign currency

| Column              | Value required | Meaning                                               |
| ------------------- | -------------- | ----------------------------------------------------- |
| `original_amount`   | no             | Amount in the foreign currency, same sign as `amount` |
| `original_currency` | no             | Currency of `original_amount`                         |
| `fx_rate`           | no             | Units of foreign currency per 1 unit of `currency`    |
| `fx_fee`            | no             | Conversion fee, in `currency`                         |

### Investments

| Column            | Value required | Meaning                                     |
| ----------------- | -------------- | ------------------------------------------- |
| `ticker`          | no             | Symbol                                      |
| `isin`            | no             | ISIN                                        |
| `instrument_name` | no             | Fund or share name                          |
| `quantity`        | no             | Units, positive acquired, negative disposed |
| `price`           | no             | Unit price                                  |
| `price_currency`  | no             | Currency of `price`; `GBX` for pence        |
| `fees`            | no             | Other fees, in `currency`                   |
| `withholding_tax` | no             | Tax deducted at source, in `currency`       |

## Less likely data

| Column              | Value required | Meaning                              |
| ------------------- | -------------- | ------------------------------------ |
| `value_gbp`         | no             | Sterling value of a non-GBP `amount` |
| `settlement_date`   | no             | Date a trade settled                 |
| `reference`         | no             | Bank payment reference               |
| `merchant_category` | no             | Type of shop                         |
| `country`           | no             | Merchant country                     |
| `recurring`         | no             | `true` or `false`                    |
| `status`            | no             | `pending`, `completed`, `reversed`   |
| `wallet`            | no             | Wallet, such as `spot` or `earn`     |
| `tx_hash`           | no             | Blockchain transaction hash          |

## Values of `kind`

`payment`, `refund`, `deposit`, `withdrawal`, `transfer`, `interest`, `dividend`,
`fee`, `buy`, `sell`, `free_shares`, `corporate_action`, `other`

## Sign and amount rules

- `amount` is positive for an increase in the balance (deposit) and negative for a decrease (withdrawl).
- It is the whole change, including any fees or tax. `fees`, `fx_fee` and `withholding_tax` are positive breakdowns, not to be added again.
- On a card, a purchase is negative, a repayment is positive and a balance owed is negative.
- An event with no money movement, such as a share split, has `amount` 0.

## Linked rows

Rows of one event share a `group_id`, unique within a `source` and `account_ref`.
A swap of one coin for another is two rows: one negative, one positive.
A share purchase paid in cash is one row, with `amount` and `quantity`.

## Revisions

Change the revision (`txn-2`, and so on) when a column is added, removed, moved or changes meaning. A reader picks its loader from `revision`, checks the exact header for that revision, and rejects revisions it does not know.

## Example

A made-up card purchase:

```
revision,transaction_date,date,time,statement_date,source,account_type,account_ref,seq,kind,description,amount,currency,sort_code,card_holder,type,balance,location,counterparty,external_id,group_id,source_file,source_line,original_amount,original_currency,fx_rate,fx_fee,ticker,isin,instrument_name,quantity,price,price_currency,fees,withholding_tax,value_gbp,settlement_date,reference,merchant_category,country,recurring,status,wallet,tx_hash
txn-1,2026-05-21,2026-05-22,-,2026-06-01,example-card-pdf,card,0000,1,payment,EXAMPLE CAFE,-4.50,GBP,-,-,-,-,Abingdon,-,-,-,example.pdf,2,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-
```
