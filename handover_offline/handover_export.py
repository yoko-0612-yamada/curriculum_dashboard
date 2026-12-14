"""Windows offline classroom handover exporter. No application imports."""
import argparse
from datetime import date, datetime
from io import BytesIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.cell import range_boundaries
from openpyxl.workbook.properties import CalcProperties

from convert import day, project
from schema import CONFIRMATION_FILE, INPUT_NAMES, SCHEMA, parse
from snapshot import CONFIRMATION, ExportError, capture, digest, local_windows_path

REFERENCE = 'ec7c76022b1a81169bccb28955cdf25be075a206'
TEMPLATE_DIGEST = 'abcc5bfa0570756a0c9a66cf4c27fd7387dd9722308724560f7b4660a335812a'
TEMPLATE = Path(__file__).with_name('template.xlsx')
ALLOWED_ENCODINGS = ('utf-8-sig','cp932')
STYLED_HEADER = PatternFill('solid', fgColor='007B71')


def details(sheet, values):
    for col,value in enumerate(values,1):
        cell = sheet.cell(1,col)
        write(cell,value)
        cell.fill=STYLED_HEADER
        cell.font=Font(color='FFFFFF',bold=True)
        sheet.column_dimensions[cell.column_letter].width=24
    sheet.freeze_panes='A2'


def write(cell, value):
    if isinstance(value,str):
        if len(value)>32767:
            raise ExportError('Excelの文字数上限を超える入力があるため停止します。')
        cell.value=value or None
        if value:
            cell.data_type='s'
    else:
        cell.value=value


def add_row(sheet, index, values):
    for pos,value in enumerate(values,1):
        write(sheet.cell(index,pos),value)


def known_structured_exports(name, spec):
    # Source schedule/correction labels can also carry locally added descriptions.
    # Do not leak them through the preserved archive tables. Count categories are
    # derived from the approved code rules separately.
    exclude = {
        'monthly_schedule': {'source'},
        'schedule_correction_log': {'source','operation'},
        'progress_log': {'item'},
    }.get(name,set())
    return tuple(key for key in spec.required+spec.optional if key not in exclude)


def workbook_bytes(projected,tables,state,contents,as_of,view_date):
    blob=TEMPLATE.read_bytes()
    if digest(blob)!=TEMPLATE_DIGEST:
        raise ExportError('テンプレートが検証版と一致しません。')
    book=load_workbook(BytesIO(blob),keep_links=False)
    book.calculation=CalcProperties(calcMode='auto',fullCalcOnLoad=True,forceFullCalc=True)
    write(book['今日の教室']['B4'],view_date)
    write(book['今日の教室']['E4'],as_of.replace(day=1))
    written = {}
    for name, records in projected.items():
        if name in book:
            sheet=book[name]
            table=next(iter(sheet.tables.values()))
            _, header, _, limit=range_boundaries(table.ref)
            if len(records)>limit-header:
                raise ExportError(f'テンプレートの入力容量を超えています（{name}）。')
        elif name=='サブ課題現在位置':
            sheet=book.create_sheet(name)
            details(sheet,['生徒ID','サブ教材ID','サブ教材名','現在の課題ID','有効状態','更新日時'])
            header=1
        else:
            raise ExportError('出力先シートの対応が見つかりません。')
        for r,values in enumerate(records,header+1):
            for c,value in enumerate(values,1):
                cell=sheet.cell(r,c)
                if cell.data_type=='f':
                    raise ExportError('転記先が計算欄に重なるため停止します。')
                write(cell,value)
        written[name]=(header,records)

    report=book.create_sheet('出力確認')
    details(report,['確認項目','値','シート','記録行数','原本SHA-256'])
    for n,(label,value) in enumerate([
        ('参照Git版',REFERENCE),('Excel様式','12C＋ローカル出力版1'),('取得日',as_of),
        ('取得日時（端末のタイムゾーン付き）',datetime.now().astimezone().isoformat(timespec='seconds')),
        ('選択日',view_date),('契約回数','取得月の在籍者のみ。過去月は原本の契約履歴がなく空欄。'),
        ('原本列の範囲','承認範囲の構造化列のみ。自由記述・担当者名・添付・実PDFを除外。'),
        ('取得条件','全書込み停止の申告と停止検査。停止前の欠落や履歴は復元しない。'),
    ],2):
        add_row(report,n,[label,value])
    for ix,(name,spec) in enumerate(SCHEMA.items(),1):
        tab=f'原本{ix:02d}'
        sheet=book.create_sheet(tab)
        approved=known_structured_exports(name,spec)
        details(sheet, [*approved,*(['コース処理'] if name=='progress_log' else [])])
        rows=[]
        for row in tables[name]:
            values=[row.get(field) for field in approved]
            if name=='progress_log':
                marker=row['note']
                values.append(marker if marker in {'course_done','course_skip'} else None)
            rows.append(values)
        for n,values in enumerate(rows,2):
            add_row(sheet,n,values)
        written[tab]=(1,rows)
        add_row(report,ix+10,['入力',name+'.csv',tab,len(rows),digest(contents[name+'.csv'])])
    add_row(report,len(SCHEMA)+11,['入力',CONFIRMATION_FILE,'確定日・月',
            len(state['confirmed_dates'])+len(state['confirmed_months']),digest(contents[CONFIRMATION_FILE])])
    for row_number,(name,(_,records)) in enumerate(projected_items(written),len(SCHEMA)+13):
        add_row(report,row_number,['転記件数',name,name,len(records)])
    stream=BytesIO()
    book.save(stream)
    payload=stream.getvalue()
    verify_workbook(payload,written)
    return payload


def projected_items(written):
    return ((name,rows) for name,rows in written.items() if not name.startswith('原本'))


def verify_workbook(payload,written):
    with ZipFile(BytesIO(payload)) as archive:
        if archive.testzip() or any(
            'externalLink' in member or 'vbaProject' in member or 'connections.xml' in member
            or (member.endswith('.rels') and b'TargetMode="External"' in archive.read(member))
            for member in archive.namelist()
        ):
            raise ExportError('出力ブックの構造を検証できません。')
    reloaded=load_workbook(BytesIO(payload),read_only=True,keep_links=False)
    try:
        for name,(header,records) in written.items():
            if not records:
                continue
            width=max(map(len,records))
            actual_rows=reloaded[name].iter_rows(min_row=header+1,max_row=header+len(records),max_col=width)
            for row,record in zip(actual_rows,records,strict=True):
                for cell,value in zip(row,record):
                    expected=None if value=='' else value
                    if isinstance(expected,date):
                        actual=cell.value.date() if hasattr(cell.value,'date') else cell.value
                    else:
                        actual=cell.value
                    if actual!=expected or (isinstance(expected,str) and cell.data_type!='s'):
                        raise ExportError(f'保存後の内容・型を照合できません（{name}）。')
    finally:
        reloaded.close()


def publish(temp,destination):
    """Create the final name atomically, refusing replacement."""
    try:
        if os.name=='nt':
            os.rename(temp,destination)
        else:  # used for this task's synthetic verification
            os.link(temp,destination)
    except FileExistsError as error:
        raise ExportError('同名のファイルがあるため上書きせず停止しました。') from error


def export(root,destination,confirmation,as_of,view_date,encoding,*,acquire=capture):
    root,destination=root.resolve(strict=True),destination.parent.resolve(strict=True)/destination.name
    if (destination.suffix.lower()!='.xlsx' or (destination.name.startswith(('.', '~')) or ':' in destination.name or destination.is_reserved())
            or root in (destination.parent,*destination.parent.parents)
            or destination.parent in root.parents or os.path.lexists(destination)):
        raise ExportError('未使用のxlsx名と、入力とは別のローカル出力フォルダを指定してください。')
    if encoding not in ALLOWED_ENCODINGS:
        raise ExportError('文字コードを確認してください。')
    with acquire(root,INPUT_NAMES,confirmation) as (contents,verify):
        tables,state=parse(contents,encoding)
        projected=project(tables,state,as_of,view_date)
        payload=workbook_bytes(projected,tables,state,contents,as_of,view_date)
        with TemporaryDirectory(prefix='.handover-',dir=destination.parent) as scratch:
            staged=Path(scratch)/'workbook.xlsx'
            with staged.open('xb') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            if digest(staged.read_bytes())!=digest(payload):
                raise ExportError('一時ファイルのハッシュが一致しません。')
            verify()
            publish(staged,destination)


def main(argv=None):
    parser=argparse.ArgumentParser(description='教室アプリとすべての書込みを停止後に使うExcel出力')
    parser.add_argument('--data-dir',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--encoding',choices=ALLOWED_ENCODINGS,default='utf-8-sig')
    parser.add_argument('--view-date',help='今日の教室の初期表示（YYYY-MM-DD）')
    args=parser.parse_args(argv)
    try:
        root=local_windows_path(args.data_dir)
        parent=local_windows_path(args.output.parent)
        if not root.is_dir() or not parent.is_dir():
            raise ExportError('入出力のフォルダを指定してください。')
        print('アプリ・他端末・同期・バックグラウンド・CSV編集をすべて停止してください。')
        print('停止を確認できたときだけ次の語句を入力してください。')
        attestation=input(f'{CONFIRMATION}: ')
        today=date.today()
        view=day(args.view_date,'対象日') if args.view_date else today
        export(root,parent/args.output.name,attestation,today,view,args.encoding)
    except ExportError as error:
        print(f'停止：{error}',file=sys.stderr)
        return 1
    except (OSError,ValueError,EOFError,KeyboardInterrupt):
        print('停止：ファイル操作・入力・検証のいずれかに失敗しました。',file=sys.stderr)
        return 1
    print('完了：指定先にExcelを新規作成しました。')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
