from io import BytesIO
from fastapi import FastAPI, Depends, Request, Form, Response, HTTPException, File, UploadFile, Body
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from starlette.middleware.sessions import SessionMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from sqlalchemy import bindparam
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from pydantic import BaseModel
import firebase_admin
from firebase_admin import credentials
from funchub import *
import datetime as dt
from PIL import Image
import io
import os
import json
import base64
import re
import httpx
from typing import Optional
from urllib.parse import quote


from database import engine, async_session, get_db

app = FastAPI()

app.add_middleware(SessionMiddleware, secret_key=os.getenv("SESSION_SECRET_KEY", "supersecretkey"))
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 모든 도메인 허용
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")
app.mount("/thumbnails", StaticFiles(directory="static/img/members/"), name="thumbnails")
MEMBERPHOTO_DIR = "./static/img/members"
BASE_DIR = Path(__file__).resolve().parent
cert_path = BASE_DIR / "common" / "r15addr-firebase-adminsdk-fbsvc-87610d6413.json"
if not firebase_admin._apps and cert_path.exists():
    cred = credentials.Certificate(str(cert_path))
    firebase_admin.initialize_app(cred)


@app.on_event("startup")
async def initialize_mobile_login_stats():
    try:
        async with engine.begin() as connection:
            await connection.execute(text("""
                CREATE TABLE IF NOT EXISTS mobileLoginStats (
                    memberNo BIGINT NOT NULL PRIMARY KEY,
                    loginCount BIGINT UNSIGNED NOT NULL DEFAULT 0,
                    lastLoginAt DATETIME NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """))
    except Exception as e:
        print(f"[Warning] Failed to initialize mobileLoginStats on startup (DB may be offline): {e}")


@app.get("/favicon.ico")
async def favicon():
    return {"detail": "Favicon is served at /static/favicon.ico"}


@app.post("/uploaddoc/{clubno}")
async def upload_doc(request: Request, clubno: int, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    try:
        contents = await file.read()
        query = text("INSERT INTO lionsDoc (clubNo,cDocument) VALUES (:memno, :docs)")
        result = await db.execute(query, {"memno": clubno, "docs": contents})
        await db.commit()
        return RedirectResponse(f"/doclist/{clubno}", status_code=303)
    except Exception as e:
        return RedirectResponse(f"/doclist/{clubno}", status_code=303)


@app.post("/upload/{memberno}")
async def upload_image(request: Request, memberno: int, file: UploadFile = File(...),
                       db: AsyncSession = Depends(get_db)):
    try:
        if not file.content_type.startswith('image/'):
            raise HTTPException(status_code=400, detail="File type not supported.")
        contents = await file.read()

        # 102400(100KB) -> 51200(50KB)로 변경
        contents = await resize_image_if_needed(contents, max_bytes=51200)

        os.makedirs(MEMBERPHOTO_DIR, exist_ok=True)
        image = Image.open(io.BytesIO(contents))
        thumbnail_path = os.path.join(MEMBERPHOTO_DIR, f"mphoto_{memberno}.png")
        image.save(thumbnail_path, format="PNG")
        return RedirectResponse(f"/memberdetail/{memberno}", status_code=303)
    except Exception as e:
        print(f"Error: {e}")
        return RedirectResponse(f"/memberdetail/{memberno}", status_code=303)


@app.post("/uploadnamecard/{memberno}")
async def upload_ncimage(request: Request, memberno: int, file: UploadFile = File(...),
                         db: AsyncSession = Depends(get_db)):
    try:
        if not file.content_type.startswith('image/'):
            raise HTTPException(status_code=400, detail="File type not supported.")
        contents = await file.read()
        contents = await resize_image_if_needed(contents, max_bytes=102400)
        os.makedirs(MEMBERPHOTO_DIR, exist_ok=True)
        image = Image.open(io.BytesIO(contents))
        thumbnail_path = os.path.join(MEMBERPHOTO_DIR, f"ncard_{memberno}.png")
        image.save(thumbnail_path, format="PNG")
        return RedirectResponse(f"/memberdetail/{memberno}", status_code=303)
    except Exception as e:
        print(f"Error: {e}")
        return RedirectResponse(f"/memberdetail/{memberno}", status_code=303)


@app.post("/uploadspphoto/{memberno}")
async def upload_spimage(request: Request, memberno: int, file: UploadFile = File(...),
                         db: AsyncSession = Depends(get_db)):
    try:
        if not file.content_type.startswith('image/'):
            raise HTTPException(status_code=400, detail="File type not supported.")
        contents = await file.read()
        contents = await resize_image_if_needed(contents, max_bytes=102400)
        os.makedirs(MEMBERPHOTO_DIR, exist_ok=True)
        image = Image.open(io.BytesIO(contents))
        thumbnail_path = os.path.join(MEMBERPHOTO_DIR, f"sphoto_{memberno}.png")
        image.save(thumbnail_path, format="PNG")
        return RedirectResponse(f"/memberdetail/{memberno}", status_code=303)
    except Exception as e:
        print(f"Error: {e}")
        return RedirectResponse(f"/memberdetail/{memberno}", status_code=303)

@app.get("/", response_class=HTMLResponse)
async def login_form(request: Request):
    if request.session.get("user_No"):
        return RedirectResponse(url="/success", status_code=303)
    return templates.TemplateResponse("login/login.html", {"request": request})


@app.post("/login")
async def login(request: Request, response: Response, username: str = Form(...), password: str = Form(...),
                db: AsyncSession = Depends(get_db)):
    query = text(
        "SELECT userNo, userName, userRole, defaultRegion, defaultClubno, userPassword FROM lionsUser WHERE userId = :username AND COALESCE(attrib, '') NOT LIKE '%XXX%'")
    result = await db.execute(query, {"username": username})
    user = result.fetchone()

    if not user:
        return templates.TemplateResponse("login/login.html", {"request": request, "error": "Invalid credentials"})

    user_no = user[0]
    stored_password = user[5] or ""
    authenticated = False

    if verify_password(password, stored_password):
        authenticated = True
    elif isinstance(stored_password, str) and stored_password.strip() == password:
        new_hashed_password = get_password_hash(password)
        update_sql = text("UPDATE lionsUser SET userPassword = :passwd WHERE userNo = :userno")
        await db.execute(update_sql, {"passwd": new_hashed_password, "userno": user_no})
        await db.commit()
        authenticated = True

    if not authenticated:
        return templates.TemplateResponse("login/login.html", {"request": request, "error": "Invalid credentials"})

    request.session["user_No"] = user[0]
    request.session["user_Name"] = user[1]
    request.session["user_Role"] = user[2]
    request.session["user_Region"] = user[3]
    request.session["user_Clubno"] = user[4]
    if user[2] == 'CUSER':
        request.session["user_Circleno"] = user[4]
    return RedirectResponse(url="/success", status_code=303)


@app.get("/success", response_class=HTMLResponse)
async def success_page(request: Request):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    return templates.TemplateResponse("member/mainClub.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/userEdit", response_class=HTMLResponse)
async def user_edit(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    userdtl = await get_userdtl(user_No, db)
    clublist = await get_clublist(db)
    circlelist = await get_circlelist(db)
    print(circlelist)
    return templates.TemplateResponse("login/userEdit.html", {
        "request": request, "user_No": user_No, "user_Role": request.session.get("user_Role"),
        "user_Name": request.session.get("user_Name"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"), "userdtl": userdtl, "clublist": clublist, "circlelist": circlelist
    })


@app.post("/updateuser")
async def update_user(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/", status_code=303)
    form_data = await request.form()
    uno = form_data.get("uno")
    if str(user_No) != str(uno) and request.session.get("user_Role") != "ADMIN":
        raise HTTPException(status_code=403, detail="수정 권한이 없습니다.")
    regno = form_data.get("regno")
    user_role = request.session.get("user_Role")
    clubno = form_data.get("circlelst") if user_role == "CUSER" else form_data.get("clublst")

    query = text("""
        UPDATE lionsUser 
        SET defaultRegion = :regno, defaultClubno = :clubno 
        WHERE userNo = :uno
    """)
    await db.execute(query, {"regno": regno, "clubno": clubno, "uno": uno})
    await db.commit()

    request.session["user_Region"] = regno
    request.session["user_Clubno"] = clubno
    if user_role == "CUSER":
        request.session["user_Circleno"] = clubno

    return RedirectResponse(url="/userEdit", status_code=303)


@app.post("/changeuserpass")
async def change_password(request: Request, data: dict = Body(...), db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    if str(user_No) != str(data.get("uno")) and request.session.get("user_Role") != "ADMIN":
        raise HTTPException(status_code=403, detail="권한이 없습니다.")
    if not data.get("passwd"):
        raise HTTPException(status_code=400, detail="비밀번호를 입력해주세요.")
    hashed_password = get_password_hash(data["passwd"])
    sql = text("UPDATE lionsUser SET userPassword = :passwd WHERE userNo = :userno")
    await db.execute(sql, {"passwd": hashed_password, "userno": data["uno"]})
    await db.commit()
    return {"result": "success"}


@app.get("/userHome", response_class=HTMLResponse)
async def user_home(request: Request):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    return templates.TemplateResponse("member/mainClub.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/rmemberList/{regno}", response_class=HTMLResponse)
async def rmemberList(request: Request, regno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    rmember = await get_regionmemberlist(regno, db)
    return templates.TemplateResponse("member/regionmemberList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "rmember": rmember,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/getcirclemembers/{circleno}", response_class=JSONResponse)
async def getcirclemembers(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    rows = await get_circlememberlist(circleno, db)
    members = [row_to_dict(row) for row in rows]
    return JSONResponse({"members": members})


@app.get("/circlememberList/{circleno}", response_class=HTMLResponse)
async def ccmemberList(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    allmembers = await get_memberlist(db)
    cmember = await get_circlememberlist(circleno, db)
    circledtl = await get_circledtl(circleno, db)
    return templates.TemplateResponse("member/circlememberList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "circledtl": circledtl, "cmembers": cmember,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno"),
        "allmembers": allmembers
    })


@app.get("/editcirclemember/{circleno}/{memberno}", response_class=HTMLResponse)
async def editcirclemember(request: Request, circleno: int, memberno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    ranks = await get_ranklistcircle(db)
    cmemberdtl = await get_circlememberdtl(circleno, memberno, db)
    return templates.TemplateResponse("member/circlememberdtl.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "circlerank": ranks, "cmember": cmemberdtl,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/memberList", response_class=HTMLResponse)
async def memberList(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    members = await get_memberlist(db)
    return templates.TemplateResponse("admin/memberList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "members": members,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/mobileLoginStats", response_class=HTMLResponse)
async def mobile_login_stats(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    if request.session.get("user_Role") != "ADMIN":
        raise HTTPException(status_code=403, detail="관리자만 모바일 로그인 현황을 조회할 수 있습니다.")

    query = text("""
        SELECT s.memberNo, lm.memberName, lc.clubName, s.loginCount, s.lastLoginAt
        FROM mobileLoginStats s
        LEFT JOIN lionsMember lm ON lm.memberNo = s.memberNo
        LEFT JOIN lionsClub lc ON lc.clubNo = lm.clubNo
        ORDER BY s.loginCount DESC, s.lastLoginAt DESC
    """)
    result = await db.execute(query)
    return templates.TemplateResponse("admin/mobileLoginStats.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "members": result.fetchall(),
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.api_route("/addmember", response_class=HTMLResponse, methods=["GET", "POST"])
async def addmember(request: Request, db: AsyncSession = Depends(get_db)):
    memberName = "신규추가 회원"
    insert_q = text("INSERT INTO lionsMember (memberName) VALUES (:membername)")
    await db.execute(insert_q, {"membername": memberName})
    id_q = text("SELECT LAST_INSERT_ID()")
    result = await db.execute(id_q)
    new_memberno = result.scalar_one()
    await db.commit()
    return RedirectResponse(url=f"/memberdetail/{new_memberno}", status_code=303)


@app.api_route("/addcircle", response_class=HTMLResponse, methods=["GET", "POST"])
async def addcircle(request: Request, db: AsyncSession = Depends(get_db)):
    if not request.session.get("user_No"):
        return RedirectResponse(url="/")
    if request.session.get("user_Role") != "ADMIN":
        raise HTTPException(status_code=403, detail="관리자만 써클을 추가할 수 있습니다.")
    
    circle_name = "신규추가 써클"
    circle_type = "GOLFCIR"
    if request.method == "POST":
        form_data = await request.form()
        circle_name = form_data.get("circlename") or "신규추가 써클"
        circle_type = form_data.get("circletype") or "GOLFCIR"

    query = text("INSERT INTO lionsCircle (circleName, circleType) VALUES (:circlename, :circletype)")
    await db.execute(query, {"circlename": circle_name, "circletype": circle_type})
    result = await db.execute(text("SELECT LAST_INSERT_ID()"))
    circle_no = result.scalar_one()
    await db.execute(
        text("INSERT INTO circleManager (userNo, circleNo) VALUES (:userno, :circleno)"),
        {"userno": request.session["user_No"], "circleno": circle_no},
    )
    await db.commit()
    return RedirectResponse(f"/editcircle/{circle_no}", status_code=303)


@app.get("/memberdetail/{memberno}", response_class=HTMLResponse)
async def memberDetail(request: Request, memberno: int, from_club: Optional[int] = None, from_clubname: Optional[str] = None, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    memberdtl = await get_memberdetail(memberno, db)
    myphoto = await get_photo(memberno, db)
    ncphoto = await get_namecard(memberno, db)
    spphoto = await get_spphoto(memberno, db)
    clublist = await get_clublist(db)
    ranklist = await get_ranklist(db)

    origin_clubno = from_club
    origin_clubname = from_clubname

    # from_club이 없으면 회원의 현재 DB 소속 클럽을 원래 클럽으로 간주
    if not origin_clubno and memberdtl and memberdtl[9]:
        origin_clubno = memberdtl[9]

    if origin_clubno and not origin_clubname:
        for club in clublist:
            if club[0] == origin_clubno:
                origin_clubname = club[1]
                break

    # 회원의 소속 써클 목록 조회
    mc_res = await db.execute(text("""
        SELECT cm.cmId, cm.circleNo, lc.circleName, lc.circleType,
               COALESCE(lr.rankTitlekor, '회원') AS circleRankTitle,
               cm.circlePeriod
        FROM circleMember cm
        JOIN lionsCircle lc ON cm.circleNo = lc.circleNo
        LEFT JOIN lionsRank lr ON cm.rankNo = lr.rankNo
        WHERE cm.memberNo = :memberno
          AND cm.attrib = '1000010000'
          AND COALESCE(lc.attrib, '') NOT LIKE '%XXX%'
        ORDER BY lc.circleName ASC
    """), {"memberno": memberno})
    member_circles = [dict(r._mapping) for r in mc_res.fetchall()]

    return templates.TemplateResponse("member/memberDetail.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "memberdtl": memberdtl, "myphoto": myphoto,
        "clublist": clublist, "ranklist": ranklist, "ncphoto": ncphoto, "spphoto": spphoto,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno"),
        "origin_clubno": origin_clubno, "origin_clubname": origin_clubname,
        "member_circles": member_circles
    })

@app.get("/mymemberdetail/{memberno}", response_class=HTMLResponse)
async def mymemberDetail(request: Request, memberno: int, from_club: Optional[int] = None, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    memberdtl = await get_memberdetail(memberno, db)
    myphoto = await get_photo(memberno, db)
    ncphoto = await get_namecard(memberno, db)
    spphoto = await get_spphoto(memberno, db)
    clublist = await get_clublist(db)
    ranklist = await get_ranklist(db)

    user_clubno = request.session.get("user_Clubno")
    origin_clubno = from_club or (memberdtl[9] if memberdtl and memberdtl[9] else user_clubno) or user_clubno

    origin_clubname = ""
    if origin_clubno:
        for club in clublist:
            if club[0] == origin_clubno:
                origin_clubname = club[1]
                break

    # 회원의 소속 써클 목록 조회
    mc_res = await db.execute(text("""
        SELECT cm.cmId, cm.circleNo, lc.circleName, lc.circleType,
               COALESCE(lr.rankTitlekor, '회원') AS circleRankTitle,
               cm.circlePeriod
        FROM circleMember cm
        JOIN lionsCircle lc ON cm.circleNo = lc.circleNo
        LEFT JOIN lionsRank lr ON cm.rankNo = lr.rankNo
        WHERE cm.memberNo = :memberno
          AND cm.attrib = '1000010000'
          AND COALESCE(lc.attrib, '') NOT LIKE '%XXX%'
        ORDER BY lc.circleName ASC
    """), {"memberno": memberno})
    member_circles = [dict(r._mapping) for r in mc_res.fetchall()]

    return templates.TemplateResponse("myclub/mymemberDetail.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "memberdtl": memberdtl, "myphoto": myphoto,
        "clublist": clublist, "ranklist": ranklist, "ncphoto": ncphoto, "spphoto": spphoto,
        "user_region": request.session.get("user_Region"), "user_clubno": user_clubno,
        "origin_clubno": origin_clubno, "origin_clubname": origin_clubname,
        "member_circles": member_circles
    })


@app.post("/member/leavecircle/{cmid}")
async def member_leave_circle(request: Request, cmid: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)

    try:
        data = await request.json()
    except Exception:
        data = {}
    password = (data.get("password") or "").strip()
    if not password:
        return JSONResponse({"status": "error", "message": "탈퇴를 진행하려면 로그인 암호를 입력해 주세요."}, status_code=400)

    # 현재 로그인 사용자의 비밀번호 확인
    u_res = await db.execute(text("""
        SELECT userPassword FROM lionsUser
        WHERE userNo = :userNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"userNo": user_No})
    u_row = u_res.fetchone()
    stored_pw = u_row[0] if u_row and u_row[0] else ""

    if not (verify_password(password, stored_pw) or stored_pw.strip() == password):
        return JSONResponse({"status": "error", "message": "암호가 일치하지 않습니다."}, status_code=403)

    await db.execute(text("""
        UPDATE circleMember
        SET attrib = 'XXXDELXXX'
        WHERE cmId = :cmid
    """), {"cmid": cmid})
    await db.commit()
    return JSONResponse({"status": "success", "message": "소속 써클에서 탈퇴 처리되었습니다."})


@app.post("/update_memberdtl/{memberno}", response_class=HTMLResponse)
async def update_memberdtl(request: Request, memberno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    from_club = form_data.get("from_club")
    from_clubname = form_data.get("from_clubname")
    data4update = {
        "memberName": form_data.get("membername"), "memberMF": form_data.get("gender"),
        "memberBirth": form_data.get("birthdate"),
        "memberSns": form_data.get("memberSns"), "memberSeccode": (form_data.get("contact") or "").replace('-', ''),
        "memberAddress": form_data.get("home_address"),
        "memberPhone": form_data.get("contact"), "memberEmail": form_data.get("email"),
        "memberJoindate": form_data.get("joindate"),
        "clubNo": form_data.get("clublst"), "sponserNo": form_data.get("sponserNo"), "addMemo": form_data.get("memo"),
        "rankNo": form_data.get("ranklst"), "officeAddress": form_data.get("office_address"),
        "spouseName": form_data.get("spname"),
        "spousePhone": form_data.get("spphone"), "spouseBirth": form_data.get("spbirth"),
        "clubRank": form_data.get("clubrank"),
        "isSolarbirth": form_data.get("isSolarbirth"),
        "isSpSolarbirth": form_data.get("isSpSolarbirth"),
    }
    update_fields = {key: value for key, value in data4update.items() if value is not None}
    set_clause = ", ".join([f"{key} = :{key}" for key in update_fields.keys()])
    query = text(f"UPDATE lionsMember SET {set_clause} WHERE memberNo = :memberNo")
    update_fields["memberNo"] = memberno
    await db.execute(query, update_fields)
    await db.commit()

    params = []
    if from_club:
        params.append(f"from_club={from_club}")
    if from_clubname:
        params.append(f"from_clubname={quote(str(from_clubname))}")
    qs = ("?" + "&".join(params)) if params else ""
    return RedirectResponse(f"/memberdetail/{memberno}{qs}", status_code=303)


@app.post("/update_mymemberdtl/{memberno}", response_class=HTMLResponse)
async def update_mymemberdtl(request: Request, memberno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    from_club = form_data.get("from_club")
    data4update = {
        "memberName": form_data.get("membername"), "memberMF": form_data.get("gender"),
        "memberBirth": form_data.get("birthdate"),
        "memberSns": form_data.get("memberSns"), "memberSeccode": (form_data.get("contact") or "").replace('-', ''),
        "memberAddress": form_data.get("home_address"),
        "memberPhone": form_data.get("contact"), "memberEmail": form_data.get("email"),
        "memberJoindate": form_data.get("joindate"),
        "clubNo": form_data.get("clublst"), "sponserNo": form_data.get("sponserNo"), "addMemo": form_data.get("memo"),
        "rankNo": form_data.get("ranklst"), "officeAddress": form_data.get("office_address"),
        "spouseName": form_data.get("spname"),
        "spousePhone": form_data.get("spphone"), "spouseBirth": form_data.get("spbirth"),
        "clubRank": form_data.get("clubrank"),"isSolarbirth": form_data.get("isSolarbirth"),"isSpSolarbirth": form_data.get("isSpSolarbirth"),
    }
    update_fields = {key: value for key, value in data4update.items() if value is not None}
    set_clause = ", ".join([f"{key} = :{key}" for key in update_fields.keys()])
    query = text(f"UPDATE lionsMember SET {set_clause} WHERE memberNo = :memberNo")
    update_fields["memberNo"] = memberno
    await db.execute(query, update_fields)
    await db.commit()

    qs = f"?from_club={from_club}" if from_club else ""
    return RedirectResponse(f"/mymemberdetail/{memberno}{qs}", status_code=303)


def get_current_lions_feeyear() -> str:
    today = dt.date.today()
    start_year = today.year if today.month >= 7 else today.year - 1
    return f"{start_year}-{start_year + 1}"


async def get_club_fee_summary(clubno: int, fee_year: str, db: AsyncSession):
    """클럽의 회비 항목, 회원별 부과액·납부액·잔액 요약 맵 반환"""
    items_res = await db.execute(text("""
        SELECT itemNo, itemName, defaultAmount, sortOrder
        FROM clubFeeItem
        WHERE clubNo = :clubNo AND feeYear = :feeYear AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        ORDER BY sortOrder ASC, itemNo ASC
    """), {"clubNo": clubno, "feeYear": fee_year})
    items = [dict(r._mapping) for r in items_res.fetchall()]

    due_res = await db.execute(text("""
        SELECT memberNo, itemNo, dueAmount
        FROM clubMemberFee
        WHERE clubNo = :clubNo AND feeYear = :feeYear AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"clubNo": clubno, "feeYear": fee_year})
    due_map = {}
    for r in due_res.fetchall():
        due_map[(r[0], r[1])] = int(r[2] or 0)

    pay_res = await db.execute(text("""
        SELECT memberNo, itemNo, SUM(payAmount) AS paidSum, COUNT(*) AS payCnt, MAX(payDate) AS lastPayDate
        FROM clubFeePayment
        WHERE clubNo = :clubNo AND feeYear = :feeYear AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        GROUP BY memberNo, itemNo
    """), {"clubNo": clubno, "feeYear": fee_year})
    pay_map = {}
    for r in pay_res.fetchall():
        pay_map[(r[0], r[1])] = {
            "paid": int(r[2] or 0),
            "cnt": int(r[3] or 0),
            "lastDate": str(r[4]) if r[4] else ""
        }

    return items, due_map, pay_map


@app.get("/clubmemberList/{clubno}/{clubname}", response_class=HTMLResponse)
async def clubmemberList(request: Request, clubno: int, clubname: str, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    cmembers = await get_clubmemberlist(clubno, db)
    fee_year = get_current_lions_feeyear()
    fee_items, due_map, pay_map = await get_club_fee_summary(clubno, fee_year, db)

    fee_summary = {}
    for m in cmembers:
        mno = m[0]
        t_due = 0
        t_paid = 0
        for it in fee_items:
            ino = it["itemNo"]
            d_amt = due_map.get((mno, ino), it["defaultAmount"]) if (mno, ino) in due_map else it["defaultAmount"]
            p_amt = pay_map.get((mno, ino), {}).get("paid", 0)
            t_due += d_amt
            t_paid += p_amt
        t_rem = t_due - t_paid
        fee_summary[mno] = {"due": t_due, "paid": t_paid, "remain": t_rem}

    return templates.TemplateResponse("member/memberList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "clubName": clubname, "cmembers": cmembers,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno"),
        "clubno": clubno, "fee_year": fee_year, "fee_items": fee_items, "fee_summary": fee_summary
    })

@app.get("/myclubmemberList/{clubno}", response_class=HTMLResponse)
async def myclubmemberList(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    cmembers = await get_clubmemberlist(clubno, db)
    fee_year = get_current_lions_feeyear()
    fee_items, due_map, pay_map = await get_club_fee_summary(clubno, fee_year, db)

    fee_summary = {}
    for m in cmembers:
        mno = m[0]
        t_due = 0
        t_paid = 0
        for it in fee_items:
            ino = it["itemNo"]
            d_amt = due_map.get((mno, ino), it["defaultAmount"]) if (mno, ino) in due_map else it["defaultAmount"]
            p_amt = pay_map.get((mno, ino), {}).get("paid", 0)
            t_due += d_amt
            t_paid += p_amt
        t_rem = t_due - t_paid
        fee_summary[mno] = {"due": t_due, "paid": t_paid, "remain": t_rem}

    return templates.TemplateResponse("myclub/mymemberList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "cmembers": cmembers,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno"),
        "clubno": clubno, "fee_year": fee_year, "fee_items": fee_items, "fee_summary": fee_summary
    })


@app.get("/clubmemberCards/{clubno}/{clubname}", response_class=HTMLResponse)
async def clubmemberCards(request: Request, clubno: int, clubname: str, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    memberList = await get_clubmembercard(clubno, db)
    return templates.TemplateResponse("member/memberCards.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "clubName": clubname, "memberList": memberList,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno"),
        "clubno": clubno
    })

@app.get("/myclubmemberCards/{clubno}", response_class=HTMLResponse)
async def myclubmemberCards(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    memberList = await get_clubmembercard(clubno, db)
    return templates.TemplateResponse("myclub/mymemberCards.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "memberList": memberList,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno"),
        "clubno": clubno
    })


@app.get("/clubList", response_class=HTMLResponse)
async def clubList(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM lionsClub where attrib not like '%XXXUP%'")
    result = await db.execute(query)
    club_list = result.fetchall()
    return templates.TemplateResponse("admin/clubList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "club_list": club_list,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/editclub/{clubno}", response_class=HTMLResponse)
async def editclub(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM lionsClub where clubNo = :clubNo")
    result = await db.execute(query, {"clubNo": clubno})
    clubdtl = result.fetchone()
    clubdocs = await get_clubdocs(clubno, db)
    return templates.TemplateResponse("admin/clubDetail.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "clubdtl": clubdtl, "clubdocs": clubdocs,
        "user_clubno": clubno, "user_region": request.session.get("user_Region")
    })


@app.get("/editmyclub/{clubno}", response_class=HTMLResponse)
async def editmyclub(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM lionsClub where clubNo = :clubNo")
    result = await db.execute(query, {"clubNo": clubno})
    clubdtl = result.fetchone()
    clubdocs = await get_clubdocs(clubno, db)
    return templates.TemplateResponse("myclub/myclubDetail.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "clubdtl": clubdtl, "clubdocs": clubdocs,
        "user_clubno": clubno, "user_region": request.session.get("user_Region")
    })


@app.get("/editclubdoc/{clubno}", response_class=HTMLResponse)
async def editclubdoc(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM lionsClub where clubNo = :clubNo")
    result = await db.execute(query, {"clubNo": clubno})
    clubdtl = result.fetchone()
    return templates.TemplateResponse("admin/clubDocs.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "clubdtl": clubdtl,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/editclubdocs/{docno}", response_class=HTMLResponse)
async def editclubdocs(request: Request, docno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT a.*, b.clubName FROM lionsDoc a left join lionsClub b on a.clubNo = b.clubNo where docNo = :docNo")
    result = await db.execute(query, {"docNo": docno})
    docdtl = result.fetchone()
    return templates.TemplateResponse("admin/editclubDocs.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "docdtl": docdtl,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.post("/updateclubdoc/{clubno}")
async def updateclubdoc(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    data4docs = {
        "clubNo": clubno, "docType": form_data.get("doctype"), "docTitle": form_data.get("title"),
        "cDocument": form_data.get("content"),
    }
    querys = text(f"SELECT * from lionsDoc where clubNo = :clubNo and docType = :docType")
    result = await db.execute(querys, data4docs)
    docresult = result.fetchone()
    if docresult:
        queryup = text(
            "UPDATE lionsDoc SET modDate = :timenow , attrib = :updattrib WHERE clubNo = :clubno and docType = :doctype")
        timenow = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        await db.execute(queryup, {"timenow": timenow, "updattrib": "XXXUPXXXUP", "clubno": clubno,
                                   "doctype": form_data.get("doctype")})
    query = text(
        "INSERT INTO lionsDoc (clubNo,docType,docTitle,cDocument) values (:clubNo,:docType,:docTitle,:cDocument)")
    await db.execute(query, data4docs)
    await db.commit()
    return RedirectResponse(f"/editclub/{clubno}", status_code=303)


@app.post("/updateclubdocs/{docno}")
async def updateclubdocs(request: Request, docno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    clubno = form_data.get("clubno")
    data4docs = {
        "docNo": docno,
        "clubNo": clubno,
        "docType": form_data.get("doctype"),
        "docTitle": form_data.get("title"),
        "cDocument": form_data.get("content"),
    }
    querys = text("SELECT * from lionsDoc where clubNo = :clubNo and docType = :docType")
    result = await db.execute(querys, data4docs)
    docresult = result.fetchone()
    if docresult:
        queryup = text(
            "UPDATE lionsDoc SET modDate = :timenow , attrib = :updattrib WHERE clubNo = :clubno and docType = :doctype")
        timenow = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        await db.execute(queryup, {
            "timenow": timenow,
            "updattrib": "XXXUPXXXUP",
            "clubno": clubno,
            "doctype": form_data.get("doctype")
        })
    query = text(
        "INSERT INTO lionsDoc (clubNo,docType,docTitle,cDocument) values (:clubNo,:docType,:docTitle,:cDocument)")
    await db.execute(query, data4docs)
    await db.commit()
    return RedirectResponse(f"/editclub/{clubno}", status_code=303)


@app.post("/deleteclubdocs/{docno}/{clubno}")
async def deleteclubdocs(request: Request, docno: int, clubno:int,db: AsyncSession = Depends(get_db)):
    queryup = text("UPDATE lionsDoc SET modDate = :timenow , attrib = :updattrib WHERE docNo = :docno")
    timenow = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    await db.execute(queryup, {"timenow": timenow,"updattrib": "XXXUPXXXUP", "docno": docno})
    await db.commit()
    return RedirectResponse(f"/editmyclub/{clubno}", status_code=303)


@app.get("/popup_doc/{docno}")
async def get_popup_content(docno: int, db: AsyncSession = Depends(get_db)):
    cdoc = await get_clubdoc(docno, db)
    if cdoc: return HTMLResponse(cdoc)


@app.get("/listnotice/{regionno}", response_class=HTMLResponse)
async def listnotice(request: Request, regionno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM boardMessage where regionNo = :regionNo and attrib not like '%XXXUP%'")
    result = await db.execute(query, {"regionNo": regionno})
    noticelist = result.fetchall()
    return templates.TemplateResponse("board/noticeList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "notices": noticelist,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/clubnoticeread/{messageno}", response_class=HTMLResponse)
async def clubnoticeread(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text(
        "select cm.messageTitle , lm.memberName , na.readYN, na.attendPlan ,na.modDate from clubboardMessage cm "
        "left join lionsMember lm on cm.clubNo = lm.clubNo "
        "left join noticeAndswer na on na.noticeNo = cm.messageNo and na.memberNo = lm.memberNo "
        "where cm.messageNo = :messageNo order by lm.clubSortNo ")
    result = await db.execute(query, {"messageNo": messageno})
    noticeread = result.fetchall()
    return templates.TemplateResponse("board/clubnoticeRead.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "notices": noticeread,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/circlenoticeread/{messageno}", response_class=HTMLResponse)
async def circlenoticeread(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text(
        "select cb.messageTitle, lm.memberName, na.readYN, na.attendPlan, na.modDate "
        "from circleboardMessage cb "
        "left join circleMember cm on cm.circleNo = cb.circleNo and cm.attrib = :activeAttrib "
        "left join lionsMember lm on lm.memberNo = cm.memberNo "
        "left join noticeAndswer na on na.noticeNo = cb.messageNo and na.memberNo = cm.memberNo "
        "and na.noticeType = 'CIRCLE' "
        "where cb.messageNo = :messageNo order by lm.clubNo, lm.clubSortNo")
    result = await db.execute(query, {"messageNo": messageno, "activeAttrib": "1000010000"})
    noticeread = result.fetchall()
    if not noticeread:
        raise HTTPException(status_code=404, detail="써클 공지사항을 찾을 수 없습니다.")
    return templates.TemplateResponse("board/circlenoticeRead.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "notices": noticeread,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/regionnoticeread/{messageno}", response_class=HTMLResponse)
async def regionnoticeread(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text(
        "SELECT bm.messageTitle,lc.clubNo,lc.clubName,lm.memberNo,lm.memberName,na.readYN, na.attendPlan,na.modDate FROM boardMessage bm "
        "LEFT JOIN lionsClub lc ON lc.regionNo = bm.regionNo "
        "LEFT JOIN lionsMember lm ON lm.clubNo = lc.clubNo "
        "LEFT JOIN noticeAndswer na on bm.messageNo = na.noticeNo and lm.memberNo = na.memberNo "
        "WHERE bm.messageNo = :messageNo ORDER BY lc.clubNo, lm.memberNo")
    result = await db.execute(query, {"messageNo": messageno})
    noticeread = result.fetchall()
    return templates.TemplateResponse("board/regionnoticeRead.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "notices": noticeread,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/listanswer/{noiceno}/{noticetype}", response_class=HTMLResponse)
async def listanswer(request: Request, noticeno: int, noticetype: str, db: AsyncSession = Depends(get_db)):
    query = text("SELECT * FROM noticeAnswer where noticeNo = :noticeno and noticeType = :noticetype")
    result = await db.execute(query, {"noticeno": noticeno, "noticetype": noticetype})
    return result.fetchall()


@app.get("/listcirclenotice/{circleno}", response_class=HTMLResponse)
async def listcirclenotice(request: Request, circleno: int,db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM circleboardMessage where circleNo = :circleNo and attrib not like '%XXXUP%'")
    result = await db.execute(query, {"circleNo": circleno})
    noticelist = result.fetchall()
    query2 = text("SELECT circleName FROM lionsCircle where circleNo = :circleNo")
    result2 = await db.execute(query2, {"circleNo": circleno})
    circlename = result2.fetchone()
    return templates.TemplateResponse("board/circlenoticeList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "notices": noticelist, "circlename":circlename[0],"circleno":circleno,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/listclubnotice/{clubno}", response_class=HTMLResponse)
async def listclubnotice(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM clubboardMessage where clubNo = :clubNo and attrib not like '%XXXUP%'")
    result = await db.execute(query, {"clubNo": clubno})
    noticelist = result.fetchall()
    return templates.TemplateResponse("board/clubnoticeList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "notices": noticelist,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/addnotice/{regionno}", response_class=HTMLResponse)
async def addnotice(request: Request, regionno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    now = dt.datetime.now()
    two_weeks = now + dt.timedelta(days=14)
    fmt = '%Y-%m-%dT00:00'
    return templates.TemplateResponse("board/addnotice.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"), "from_date": now.strftime(fmt),
        "to_date": two_weeks.strftime(fmt)
    })


@app.get("/clubsms/{clubno}", response_class=HTMLResponse)
async def clubsms(request: Request, clubno: int):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    return templates.TemplateResponse("board/clubsms.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/membersms/{clubno}", response_class=HTMLResponse)
async def membersms(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    user_list = await get_clubmemberlist(clubno, db)
    return templates.TemplateResponse("board/membersms.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"), "user_list": user_list
    })


@app.get("/addclubnotice/{clubno}", response_class=HTMLResponse)
async def addclubnotice(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    now = dt.datetime.now()
    two_weeks = now + dt.timedelta(days=14)
    fmt = '%Y-%m-%dT00:00'
    return templates.TemplateResponse("board/addclubnotice.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"), "from_date": now.strftime(fmt),
        "to_date": two_weeks.strftime(fmt)
    })


@app.get("/addcirclenotice/{circleno}", response_class=HTMLResponse)
async def addcirclenotice(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    now = dt.datetime.now()
    two_weeks = now + dt.timedelta(days=14)
    fmt = '%Y-%m-%dT00:00'
    return templates.TemplateResponse("board/addcirclenotice.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"), "from_date": now.strftime(fmt),
        "to_date": two_weeks.strftime(fmt), "circleno": circleno
    })


@app.get("/editnotice/{messageno}", response_class=HTMLResponse)
async def editnotice(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM boardMessage where messageNo = :messageno")
    result = await db.execute(query, {"messageno": messageno})
    notice = result.fetchone()
    now = dt.datetime.now()
    two_weeks = now + dt.timedelta(days=14)
    fmt = '%Y-%m-%dT00:00'
    from_date = notice[6] if notice[6] is not None else now.strftime(fmt)
    to_date = notice[7] if notice[7] is not None else two_weeks.strftime(fmt)
    return templates.TemplateResponse("board/editnotice.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"), "notice": notice, "from_date": from_date, "to_date": to_date
    })


@app.get("/editclubnotice/{messageno}", response_class=HTMLResponse)
async def editclubnotice(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM clubboardMessage where messageNo = :messageno")
    result = await db.execute(query, {"messageno": messageno})
    notice = result.fetchone()
    now = dt.datetime.now()
    two_weeks = now + dt.timedelta(days=14)
    fmt = '%Y-%m-%dT00:00'
    from_date = notice[6] if notice[6] is not None else now.strftime(fmt)
    to_date = notice[7] if notice[7] is not None else two_weeks.strftime(fmt)
    return templates.TemplateResponse("board/editclubnotice.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"), "notice": notice, "from_date": from_date, "to_date": to_date
    })


@app.get("/editcirclenotice/{messageno}", response_class=HTMLResponse)
async def editcirclenotice(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM circleboardMessage where messageNo = :messageno")
    result = await db.execute(query, {"messageno": messageno})
    notice = result.fetchone()
    now = dt.datetime.now()
    two_weeks = now + dt.timedelta(days=14)
    fmt = '%Y-%m-%dT00:00'
    from_date = notice[6] if notice[6] is not None else now.strftime(fmt)
    to_date = notice[7] if notice[7] is not None else two_weeks.strftime(fmt)
    return templates.TemplateResponse("board/editcirclenotice.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"), "notice": notice, "from_date": from_date, "to_date": to_date
    })


@app.post("/updatecirclemember/{cmid}", response_class=HTMLResponse)
async def update_ccirclemember(request: Request, cmid: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    data4update = {
        "circleNo": form_data.get("circleno"), "memberNo": form_data.get("memberno"),
        "rankNo": form_data.get("rankno"), "addRemark": form_data.get("memo"),
    }
    circleno = form_data.get("circleno")
    update_fields = {key: value for key, value in data4update.items() if value is not None}
    set_clause = ", ".join([f"{key} = :{key}" for key in update_fields.keys()])
    query = text(f"UPDATE circleMember SET {set_clause} WHERE cmId = :cmid")
    update_fields["cmid"] = cmid
    await db.execute(query, update_fields)
    await db.commit()
    return RedirectResponse(f"/circlememberList/{circleno}", status_code=303)


@app.post("/updatenotice/{messageno}", response_class=HTMLResponse)
async def updatenotice(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    # form() 대신 json()으로 데이터를 받습니다.
    json_data = await request.json()

    data4update = {
        "messageTitle": json_data.get("nottitle"),
        "MessageConts": json_data.get("notmessage"),
        "MessageType": json_data.get("nottype"),
        "noticeFrom": json_data.get("notfrom"),
        "noticeTo": json_data.get("notto"),
    }

    update_fields = {key: value for key, value in data4update.items() if value is not None}
    set_clause = ", ".join([f"{key} = :{key}" for key in update_fields.keys()])

    query = text(f"UPDATE boardMessage SET {set_clause} WHERE messageNo = :messageNo")
    update_fields["messageNo"] = messageno

    await db.execute(query, update_fields)
    await db.commit()

    return RedirectResponse(f"/listnotice/{request.session.get('user_Region')}", status_code=303)


@app.post("/updateclubnotice/{messageno}", response_class=HTMLResponse)
async def update_clubnot(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    # 수정된 부분: form() 대신 json()으로 데이터를 받습니다.
    form_data = await request.json()

    data4update = {
        "messageTitle": form_data.get("nottitle"),
        "MessageConts": form_data.get("notmessage"),
        "MessageType": form_data.get("nottype"),
        "noticeFrom": form_data.get("notfrom"),
        "noticeTo": form_data.get("notto"),
    }
    update_fields = {key: value for key, value in data4update.items() if value is not None}
    set_clause = ", ".join([f"{key} = :{key}" for key in update_fields.keys()])
    query = text(f"UPDATE clubboardMessage SET {set_clause} WHERE messageNo = :messageNo")
    update_fields["messageNo"] = messageno

    await db.execute(query, update_fields)
    await db.commit()

    return RedirectResponse(f"/listclubnotice/{request.session.get('user_Clubno')}", status_code=303)


@app.post("/updatecirclenotice/{messageno}", response_class=HTMLResponse)
async def update_circlenot(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    # form() 대신 json()으로 데이터를 받습니다.
    json_data = await request.json()

    data4update = {
        "messageTitle": json_data.get("nottitle"),
        "MessageConts": json_data.get("notmessage"),
        "MessageType": json_data.get("nottype"),
        "noticeFrom": json_data.get("notfrom"),
        "noticeTo": json_data.get("notto"),
    }

    update_fields = {key: value for key, value in data4update.items() if value is not None}
    set_clause = ", ".join([f"{key} = :{key}" for key in update_fields.keys()])

    query = text(f"UPDATE circleboardMessage SET {set_clause} WHERE messageNo = :messageNo")
    update_fields["messageNo"] = messageno

    await db.execute(query, update_fields)
    await db.commit()

    query2 = text("SELECT circleNo FROM circleboardMessage where messageNo = :messageNo")
    result2 = await db.execute(query2, {"messageNo": messageno})
    circleno = result2.fetchone()[0]

    # 써클 공지 수정 시 써클 회원들에게 개별 FCM 알림 발송
    try:
        c_members = await get_circlememberlist(circleno, db)
        notice_title = json_data.get("nottitle") or "써클 공지 수정"
        for m in c_members:
            try:
                await send_fcm_topic_notice_member(
                    memberno=m[0],
                    title="써클 공지사항 변경",
                    body=notice_title
                )
            except Exception:
                pass
    except Exception as e:
        print("circle notice update FCM error:", e)

    return RedirectResponse(f"/listcirclenotice/{circleno}", status_code=303)


@app.post("/removenotice/{messageno}", response_class=HTMLResponse)
async def removenotice(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    query = text(f"UPDATE boardMessage SET attrib = :XXUP WHERE messageNo = :messageNo")
    await db.execute(query, {"XXUP": "XXXUPXXXUP", "messageNo": messageno})
    await db.commit()
    return RedirectResponse(f"/listnotice/{request.session.get('user_Region')}", status_code=303)


@app.post("/removeclubnotice/{messageno}", response_class=HTMLResponse)
async def removeclubnotice(request: Request, messageno: int, db: AsyncSession = Depends(get_db)):
    query = text(f"UPDATE clubboardMessage SET attrib = :XXUP WHERE messageNo = :messageNo")
    await db.execute(query, {"XXUP": "XXXUPXXXUP", "messageNo": messageno})
    await db.commit()
    return RedirectResponse(f"/listclubnotice/{request.session.get('user_Clubno')}", status_code=303)


@app.post("/removecirclenotice/{messageno}/{circleno}", response_class=HTMLResponse)
async def removecirclenotice(request: Request, messageno: int,circleno:int,db: AsyncSession = Depends(get_db)):
    query = text(f"UPDATE circleboardMessage SET attrib = :XXUP WHERE messageNo = :messageNo")
    await db.execute(query, {"XXUP": "XXXUPXXXUP", "messageNo": messageno})
    await db.commit()
    query2 = text(f"Select circleName from lionsCircle where circleNo = :circleNo")
    result = await db.execute(query2, {"circleNo": circleno})
    circlename = result.fetchone()
    return RedirectResponse(f"/listcirclenotice/{circleno}", status_code=303)


@app.post("/insertnotice/{regionno}", response_class=HTMLResponse)
async def insertnotice(request: Request, regionno: int, db: AsyncSession = Depends(get_db)):
    # form() 대신 json()으로 데이터를 받습니다.
    json_data = await request.json()

    data4insert = {
        "regionNo": regionno,
        "messageTitle": json_data.get("nottitle"),
        "MessageConts": json_data.get("notmessage"),
        "MessageType": json_data.get("nottype"),
        "noticeFrom": json_data.get("notfrom"),
        "noticeTo": json_data.get("notto"),
    }

    insert_fields = {key: value for key, value in data4insert.items() if value is not None}
    columns = ", ".join(insert_fields.keys())
    values = ", ".join([f":{key}" for key in insert_fields.keys()])

    query = text(f"INSERT INTO boardMessage ({columns}) VALUES ({values})")
    await db.execute(query, insert_fields)
    await db.commit()

    # FCM 알림 전송 시에도 json_data에서 제목을 가져옵니다.
    await send_fcm_topic_notice_region(regionno=regionno, title="새로운 지역 공지사항", body=json_data.get("nottitle") or "지역공지")

    return RedirectResponse(f"/listnotice/{request.session.get('user_Region')}", status_code=303)


@app.post("/insertclubnotice/{clubno}", response_class=HTMLResponse)
async def insertclubnotice(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    # form() 대신 json()으로 데이터를 받습니다.
    json_data = await request.json()

    data4insert = {
        "clubNo": clubno,
        "messageTitle": json_data.get("nottitle"),
        "MessageConts": json_data.get("notmessage"),
        "MessageType": json_data.get("nottype"),
        "noticeFrom": json_data.get("notfrom"),
        "noticeTo": json_data.get("notto"),
    }

    insert_fields = {key: value for key, value in data4insert.items() if value is not None}
    columns = ", ".join(insert_fields.keys())
    values = ", ".join([f":{key}" for key in insert_fields.keys()])

    query = text(f"INSERT INTO clubboardMessage ({columns}) VALUES ({values})")
    await db.execute(query, insert_fields)
    await db.commit()

    # FCM 알림 전송 시에도 json_data에서 제목을 가져옵니다.
    await send_fcm_topic_notice(clubno=clubno, title="새로운 클럽 공지사항", body=json_data.get("nottitle") or "클럽공지")

    return RedirectResponse(f"/listclubnotice/{request.session.get('user_Clubno')}", status_code=303)


@app.post("/insertcirclenotice/{circleno}", response_class=HTMLResponse)
async def insertcirclenotice(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    # form() 대신 json()으로 데이터를 받습니다.
    json_data = await request.json()

    data4insert = {
        "circleNo": circleno,
        "messageTitle": json_data.get("nottitle"),
        "MessageConts": json_data.get("notmessage"),
        "MessageType": json_data.get("nottype"),
        "noticeFrom": json_data.get("notfrom"),
        "noticeTo": json_data.get("notto"),
    }

    insert_fields = {key: value for key, value in data4insert.items() if value is not None}
    columns = ", ".join(insert_fields.keys())
    values = ", ".join([f":{key}" for key in insert_fields.keys()])

    query = text(f"INSERT INTO circleboardMessage ({columns}) VALUES ({values})")
    await db.execute(query, insert_fields)
    await db.commit()

    query2 = text(f"Select circleName from lionsCircle where circleNo = :circleNo")
    result = await db.execute(query2, {"circleNo": circleno})
    circlename = result.fetchone()
    circle_title = f"[{circlename[0]}] 새 공지사항" if circlename else "새로운 써클 공지사항"

    # 써클 회원들에게 개별 FCM 알림 발송
    try:
        c_members = await get_circlememberlist(circleno, db)
        for m in c_members:
            try:
                await send_fcm_topic_notice_member(
                    memberno=m[0],
                    title=circle_title,
                    body=json_data.get("nottitle") or "써클공지"
                )
            except Exception:
                pass
    except Exception as e:
        print("circle notice insert FCM error:", e)

    return RedirectResponse(f"/listcirclenotice/{circleno}", status_code=303)


@app.post("/sendclubsms/{clubno}", response_class=HTMLResponse)
async def sendclubsms(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    await send_fcm_topic_notice(clubno=clubno, title=form_data.get("smstitle") or "클럽공지",
                                body=form_data.get("smsmessage") or "클럽공지")
    return RedirectResponse(f"/clubsms/{request.session.get('user_Clubno')}", status_code=303)


@app.post("/sendmembersms/{clubno}", response_class=HTMLResponse)
async def sendmembersms(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    smstitle = form_data.get("smstitle")
    smsmessage = form_data.get("smsmessage")
    selusers = form_data.getlist("seluser")
    for memberno in selusers:
        await send_fcm_topic_notice_member(memberno=memberno, title=smstitle or "개별통지", body=smsmessage or "개별통지")
    return RedirectResponse(f"/membersms/{request.session.get('user_Clubno')}", status_code=303)


@app.get("/circlemembersms", response_class=HTMLResponse)
async def circlemembersms_default(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    user_Role = request.session.get("user_Role")
    if user_Role == "CUSER":
        default_circle = request.session.get("user_Circleno") or request.session.get("user_Clubno") or 1
        return RedirectResponse(url=f"/circlemembersms/{default_circle}", status_code=303)

    circle_list = await get_circlelist(db)
    first_circle = circle_list[0][0] if circle_list else 1
    return RedirectResponse(url=f"/circlemembersms/{first_circle}", status_code=303)


@app.get("/circlemembersms/{circleno}", response_class=HTMLResponse)
async def circlemembersms(request: Request, circleno: int, sent: int = 0, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")

    circle_list = await get_circlelist(db)
    circledtl = await get_circledtl(circleno, db)
    user_list = await get_circlememberlist(circleno, db)

    return templates.TemplateResponse("board/circlemembersms.html", {
        "request": request,
        "user_No": user_No,
        "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"),
        "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"),
        "circleno": circleno,
        "circledtl": circledtl,
        "circle_list": circle_list,
        "user_list": user_list,
        "sent_count": sent
    })


@app.post("/sendcirclemembersms/{circleno}", response_class=HTMLResponse)
async def sendcirclemembersms(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")

    form_data = await request.form()
    smstitle = form_data.get("smstitle")
    smsmessage = form_data.get("smsmessage")
    selusers = form_data.getlist("seluser")

    sent_count = 0
    for memberno in selusers:
        try:
            await send_fcm_topic_notice_member(
                memberno=memberno,
                title=smstitle or "써클 개별통지",
                body=smsmessage or "써클 개별통지"
            )
            sent_count += 1
        except Exception as e:
            print(f"sendcirclemembersms error (memberNo={memberno}):", e)

    return RedirectResponse(f"/circlemembersms/{circleno}?sent={sent_count}", status_code=303)


@app.post("/updateclub/{clubno}", response_class=HTMLResponse)
async def updateclub(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    data4update = {
        "clubName": form_data.get("clubname"), "estDate": form_data.get("estdate"), "regionNo": form_data.get("regno"),
        "officeAddr": form_data.get("offaddr"), "officeTel": form_data.get("offtel"),
        "officeFax": form_data.get("offfax"),
        "officeEmail": form_data.get("offemail"), "officeWeb": form_data.get("offweb"),
        "modDate": dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    update_fields = {key: value for key, value in data4update.items() if value is not None}
    set_clause = ", ".join([f"{key} = :{key}" for key in update_fields.keys()])
    query = text(f"UPDATE lionsClub SET {set_clause} WHERE clubNo = :clubNo")
    update_fields["clubNo"] = clubno
    await db.execute(query, update_fields)
    await db.commit()
    return RedirectResponse(f"/editclub/{clubno}", status_code=303)


@app.post("/updatecircle/{circleno}", response_class=HTMLResponse)
async def updatecircle(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    data4update = {
        "circleName": form_data.get("circlename"), "circleType": form_data.get("circletype"),
        "circleAddress": form_data.get("circleaddr"), "circleTel": form_data.get("circletel"),
    }
    update_fields = {key: value for key, value in data4update.items() if value is not None}
    set_clause = ", ".join([f"{key} = :{key}" for key in update_fields.keys()])
    query = text(f"UPDATE lionsCircle SET {set_clause} WHERE circleNo = :circleNo")
    update_fields["circleNo"] = circleno
    await db.execute(query, update_fields)
    await db.commit()
    return RedirectResponse(f"/editcircle/{circleno}", status_code=303)


@app.get("/regionclubList/{regno}", response_class=HTMLResponse)
async def regionclubList(request: Request, regno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    club_list = await get_regionclublist(regno, db)
    return templates.TemplateResponse("member/regionclubList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "club_list": club_list,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/rankList", response_class=HTMLResponse)
async def rankList(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    rank_list = await get_ranklistall(db)
    return templates.TemplateResponse("admin/rankList.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "rank_list": rank_list,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/rankDetail/{rankno}", response_class=HTMLResponse)
async def rankDetail(request: Request, rankno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    rank_dtl = await get_rankdtl(rankno, db)
    return templates.TemplateResponse("admin/rankDetail.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "rank_dtl": rank_dtl,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.post("/update_rank/{rankno}", response_class=HTMLResponse)
async def update_rank(request: Request, rankno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    data4update = {
        "rankNo": rankno, "rankTitlekor": form_data.get("rankkor"), "rankTitleeng": form_data.get("rankeng"),
        "rankDiv": form_data.get("ranktype"), "orderNo": form_data.get("orderno"), "useYN": form_data.get("useyn"),
    }
    query = text(
        "UPDATE lionsRank SET rankTitlekor = :rankTitlekor, rankTitleeng = :rankTitleeng, rankDiv = :rankDiv, orderNo = :orderNo, useYN = :useYN WHERE rankNo = :rankNo")
    await db.execute(query, data4update)
    await db.commit()
    return RedirectResponse(f"/rankDetail/{rankno}", status_code=303)


@app.get("/add_rank", response_class=HTMLResponse)
async def add_rank(request: Request, db: AsyncSession = Depends(get_db)):
    query = text(
        "INSERT INTO lionsRank (rankTitlekor, rankTitleeng, rankDiv, orderNo) values (:rankTitlekor, :rankTitleeng, :rankDiv, :orderNo)")
    await db.execute(query,
                     {"rankTitlekor": "새로 등록된 직책", "rankTitleeng": "New Rank", "rankDiv": "CLUB", "orderNo": "0"})
    await db.commit()
    return RedirectResponse(f"/rankList", status_code=303)


@app.get("/editregion/{regno}", response_class=HTMLResponse)
async def editregion(request: Request, regno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM lionsRegion where regionNo = :regNo and attrib not like :atts")
    result = await db.execute(query, {"regNo": regno, "atts": "%XXX%"})
    regiondtl = result.fetchone()
    rankmembers = await get_rankmemberlist(15, db)
    return templates.TemplateResponse("admin/regionDetail.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "regiondtl": regiondtl, "rankmembers": rankmembers,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.get("/editbis/{memberno}", response_class=HTMLResponse)
async def editbis(request: Request, memberno: int, saved: int = 0, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    query = text("SELECT * FROM memberBusiness where memberNo = :memberno and attrib not like :atts")
    result = await db.execute(query, {"memberno": memberno, "atts": "%XXX%"})
    bisdtl = result.fetchone()
    return templates.TemplateResponse("business/regBis.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "memberno": memberno,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno"),
        "saved": saved, "bisdtl": bisdtl
    })


@app.post("/update_business/{memberno}", response_class=HTMLResponse)
async def update_bisdtl(request: Request, memberno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    data4update = {
        "dt1": memberno, "dt2": form_data.get("bistitle"), "dt3": form_data.get("bisrank"),
        "dt4": form_data.get("bistype"), "dt5": form_data.get("bistypedtl"), "dt6": form_data.get("offtel"),
        "dt7": form_data.get("offaddress"), "dt8": form_data.get("offemail"), "dt9": form_data.get("offpost"),
        "dt10": form_data.get("offweb"), "dt11": form_data.get("offsns"), "dt12": form_data.get("offmemo")
    }
    queryup = text(f"UPDATE memberBusiness SET attrib = :attr WHERE memberNo = :memberno")
    await db.execute(queryup, {"memberno": memberno, "attr": "XXXUPXXXUP"})
    query = text("INSERT INTO memberBusiness (memberNo,bisTitle, bisRank, bisType,bistypeTitle,officeTel,officeAddress,officeEmail,officePostNo,officeWeb,officeSns,bisMemo) values (:dt1,:dt2,:dt3,:dt4,:dt5,:dt6,:dt7,:dt8,:dt9,:dt10,:dt11,:dt12)")
    await db.execute(query, data4update)
    await db.commit()
    return RedirectResponse(url=f"/editbis/{memberno}?saved=1", status_code=303)


@app.post("/updateregion/{regno}", response_class=HTMLResponse)
async def update_regdtl(request: Request, regno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    data4update = {
        "regionNo": form_data.get("regno"), "chairmanNo": form_data.get("chairmno"),
        "regionSlog": form_data.get("slog"), "yearFrom": form_data.get("yearfrom"), "yearTo": form_data.get("yearto"),
    }
    mdatenow = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    queryup = text(f"UPDATE lionsRegion SET attrib = :attr, modDate = :mdate WHERE regionNo = :regno")
    await db.execute(queryup, {"regno": regno, "attr": "XXXUPXXXUP", "mdate": mdatenow})
    query = text("INSERT INTO lionsRegion (regionNo,chairmanNo,regionSlog,yearFrom,yearTo) values (:regionNo,:chairmanNo,:regionSlog, :yearFrom, :yearTo)")
    await db.execute(query, data4update)
    await db.commit()
    return RedirectResponse(f"/editregion/{regno}", status_code=303)


@app.get("/boardManager/{regionno}", response_class=HTMLResponse)
async def boardManager(request: Request, regionno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    clublist = await get_regionboardlist(regionno, db)
    return templates.TemplateResponse("board/boardMain.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "clublist": clublist,
        "user_Region": request.session.get("user_Region"), "user_Clubno": request.session.get("user_Clubno")
    })


@app.get("/boardList/{clubno}/{clubname}", response_class=HTMLResponse)
async def clubboardlist(request: Request, clubno: int, clubname: str, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    clubboards = await get_clubboards(clubno, db)
    return templates.TemplateResponse("board/clubboardlist.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "clubboards": clubboards, "clubname": clubname,
        "user_clubno": clubno, "user_region": request.session.get("user_Region")
    })


@app.get("/editboard/{boardno}/{clubname}", response_class=HTMLResponse)
async def editboard(request: Request, boardno: int, clubname: str, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    boarddtl = await get_boarddtl(boardno, db)
    return templates.TemplateResponse("board/editboard.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "boarddtl": boarddtl, "clubname": clubname,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.api_route("/addboard/{clubno}", response_class=HTMLResponse, methods=["GET", "POST"])
async def addboard(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    btitle = form_data.get("btitle") or "새로 만든 게시판(제목 변경 필요)"
    btype = form_data.get("btype") or "BOARD"
    query = text(f"INSERT into lionsBoard (clubNo, boardTitle, boardType) values (:clubNo, :boardTitle, :boardType)")
    await db.execute(query, {"clubNo": clubno, "boardTitle": btitle, "boardType": btype})
    await db.commit()
    return RedirectResponse(f"/boardList/{clubno}", status_code=303)


@app.get("/requestList", response_class=HTMLResponse)
async def requestlist(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No: return RedirectResponse(url="/")
    requests = await get_requests(db)
    return templates.TemplateResponse("board/requestlist.html", {
        "request": request, "user_No": user_No, "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"), "requests": requests,
        "user_region": request.session.get("user_Region"), "user_clubno": request.session.get("user_Clubno")
    })


@app.post("/updaterequest/{requestno}")
async def updaterequest(request: Request, requestno: int, db: AsyncSession = Depends(get_db)):
    query = text(f"UPDATE requestMessage SET attrib = :attr WHERE requestNo = :requestno")
    await db.execute(query, {"requestno": requestno, "attr": "XXXUPXXXUP"})
    await db.commit()
    return JSONResponse({"result": "ok"})


@app.post("/membertocircle/{circleno}/{memberno}")
async def membertocircle(request: Request, circleno: int, memberno: int, db: AsyncSession = Depends(get_db)):
    query = text(f"select * from circleMember where circleNo = :circleno and memberNo = :memberno")
    result = await db.execute(query, {"circleno": circleno, "memberno": memberno})
    if result.rowcount == 0:
        query = text(f"INSERT into circleMember (circleNo, memberNo) values (:circleno, :memberno)")
        await db.execute(query, {"circleno": circleno, "memberno": memberno})
        await db.commit()
        return JSONResponse({"result": "ok"})
    else:
        return JSONResponse({"result": "already"})


@app.post("/membertocircleminus/{circleno}/{memberno}")
async def membertocircleminus(request: Request, circleno: int, memberno: int, db: AsyncSession = Depends(get_db)):
    query = text(f"select * from circleMember where circleNo = :circleno and memberNo = :memberno")
    result = await db.execute(query, {"circleno": circleno, "memberno": memberno})
    if result.rowcount != 0:
        query = text(f"DELETE FROM circleMember where circleNo = :circleno and memberNo = :memberno")
        await db.execute(query, {"circleno": circleno, "memberno": memberno})
        await db.commit()
        return JSONResponse({"result": "ok"})
    else:
        return JSONResponse({"result": "already"})


@app.get("/slimage/{clubno}")
async def slogan_image(clubno: int, db: AsyncSession = Depends(get_db)):
    staff = await get_clubstaffwithname(clubno, db)
    slogan = staff[1] if staff else "No Slogan"
    memberno = staff[2] if staff else 0
    name = staff[3]+"L" if staff else "No Name"
    sub1 = staff[4] if staff else 0
    sub1n = staff[5]+"L" if staff else "No Name"
    sub2 = staff[6] if staff else 0
    sub2n = staff[7]+"L" if staff else "No Name"
    sub_members = [(sub1, sub1n), (sub2, sub2n)]
    img = make_slogan_image(slogan, memberno, name, width=400, height=520, sub_members=sub_members)
    save_dir = "./static/img/members"
    os.makedirs(save_dir, exist_ok=True)
    save_path = os.path.join(save_dir, f"{clubno}logo.png")
    img.save(save_path, format="PNG")
    buf = BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return StreamingResponse(buf, media_type="image/png")


@app.post("/clubimage/{clubno}")
async def club_image(clubno: int, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    try:
        if not file.content_type.startswith('image/'):
            raise HTTPException(status_code=400, detail="File type not supported.")
        contents = await file.read()
        os.makedirs(MEMBERPHOTO_DIR, exist_ok=True)
        thumbnail_path = os.path.join(MEMBERPHOTO_DIR, f"clubImage{clubno}.jpg")
        with open(thumbnail_path, "wb") as f:
            f.write(contents)
        return JSONResponse(content={"message": "Upload successful"}, status_code=200)
    except Exception as e:
        print(f"Error: {e}")
        raise HTTPException(status_code=500, detail="Upload failed")


@app.post("/upload_clogo/{circleno}")
async def circle_image(circleno: int, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    try:
        if not file.content_type.startswith('image/'):
            raise HTTPException(status_code=400, detail="File type not supported.")
        contents = await file.read()
        os.makedirs(MEMBERPHOTO_DIR, exist_ok=True)
        thumbnail_path = os.path.join(MEMBERPHOTO_DIR, f"{circleno}circlelogo.png")
        with open(thumbnail_path, "wb") as f:
            f.write(contents)
        return JSONResponse(content={"message": "Upload successful"}, status_code=200)
    except Exception as e:
        print(f"Error: {e}")
        raise HTTPException(status_code=500, detail="Upload failed")


@app.get("/slimage_circle/{circleno}")
async def cirslogan_image(circleno: int, db: AsyncSession = Depends(get_db)):
    staff = await get_circlestaffwithname(circleno, db)
    slogan = staff[1] if staff else "No Slogan"
    memberno = staff[3] if staff else 0
    name = str(staff[4]) + "L" if staff and len(staff) > 3 and staff[3] is not None else "No Name"
    sub1 = staff[5] if staff and len(staff) > 4 else 0
    sub1n = str(staff[6]) + "L" if staff and len(staff) > 5 and staff[5] is not None else "No Name"
    sub2 = staff[7] if staff and len(staff) > 6 else 0
    sub2n = str(staff[8]) + "L" if staff and len(staff) > 7 and staff[7] is not None else "No Name"
    sub_members = [(sub1, sub1n), (sub2, sub2n)]
    img = make_slogan_image(slogan, memberno, name, width=400, height=520, sub_members=sub_members)
    save_dir = "./static/img/members"
    os.makedirs(save_dir, exist_ok=True)
    save_path = os.path.join(save_dir, f"{circleno}circlelogo.png")
    img.save(save_path, format="PNG")
    buf = BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return StreamingResponse(buf, media_type="image/png")


@app.api_route("/updateboard/{boardno}/{clubno}/{clubname}", response_class=HTMLResponse, methods=["GET", "POST"])
async def updateboard(request: Request, boardno: int, clubno: int, clubname: str, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    btitle = form_data.get("btitle")
    btype = form_data.get("btype")
    query = text(f"update lionsBoard set boardTitle=:boardTitle,boardType=:boardType where boardNo=:boardNo")
    await db.execute(query, {"boardNo": boardno, "boardTitle": btitle, "boardType": btype})
    await db.commit()
    return RedirectResponse(f"/boardList/{clubno}/{clubname}", status_code=303)


@app.api_route("/updateclubsort/{memberno}/{sortno}", response_class=HTMLResponse, methods=["GET", "POST"])
async def updatesort(request: Request, memberno: int, sortno: int, db: AsyncSession = Depends(get_db)):
    query = text(f"update lionsMember set clubSortNo=:sortNo where memberNo=:memberNo")
    await db.execute(query, {"sortNo": sortno, "memberNo": memberno})
    await db.commit()
    return JSONResponse(content={"result": "ok"})


@app.get("/clubStaff/{clubno}/{clubName}", response_class=HTMLResponse)
async def clubstaff(request: Request, clubno: int, clubName: str, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    user_Name = request.session.get("user_Name")
    user_Role = request.session.get("user_Role")
    user_region = request.session.get("user_Region")
    user_clubno = request.session.get("user_Clubno")
    staff_dtl = await get_clubstaff(clubno, db)
    clubmember = await get_clubmemberlist(clubno, db)
    if not user_No:
        return RedirectResponse(url="/")
    return templates.TemplateResponse("admin/clubStaff.html",
                                      {"request": request, "user_No": user_No, "user_Name": user_Name,"user_Role": user_Role,
                                       "clubName": clubName, "clubno": clubno,
                                       "staff_dtl": staff_dtl, "clubmember": clubmember, "user_region": user_region, "user_clubno": user_clubno})


@app.get("/myclubStaff/{clubno}", response_class=HTMLResponse)
async def clubstaff(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    user_Name = request.session.get("user_Name")
    user_Role = request.session.get("user_Role")
    user_region = request.session.get("user_Region")
    user_clubno = request.session.get("user_Clubno")
    staff_dtl = await get_clubstaff(clubno, db)
    clubmember = await get_clubmemberlist(clubno, db)
    if not user_No:
        return RedirectResponse(url="/")
    return templates.TemplateResponse("myclub/myclubStaff.html",
                                      {"request": request, "user_No": user_No, "user_Name": user_Name,"user_Role": user_Role,
                                       "clubno": clubno, "staff_dtl": staff_dtl, "clubmember": clubmember, "user_region": user_region, "user_clubno": user_clubno})


@app.get("/circleStaff/{circleno}", response_class=HTMLResponse)
async def circlestaff(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    user_Name = request.session.get("user_Name")
    user_Role = request.session.get("user_Role")
    user_region = request.session.get("user_Region")
    user_clubno = request.session.get("user_Clubno")
    circlestaff = await get_circlestaffwithname(circleno, db)
    circlembrlist = await get_circlememberlist(circleno, db)
    if not user_No:
        return RedirectResponse(url="/")
    return templates.TemplateResponse("admin/circleStaff.html", {"request": request, "user_No": user_No, "user_Name": user_Name,"user_Role": user_Role,"circle_no":circleno,
                                       "user_region": user_region, "user_clubno": user_clubno, "circlembrlist": circlembrlist, "circlestaff": circlestaff})


@app.post("/updatestaff/{clubno}", response_class=HTMLResponse)
async def update_stff(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    clubName = form_data.get("clubname")
    data4update = {
        "logPeriod": form_data.get("dutyyear"),
        "clubNo": clubno,
        "presidentNo": form_data.get("presno"),
        "secretNo": form_data.get("secrno"),
        "trNo": form_data.get("trsuno"),
        "ltNo": form_data.get("ltno"),
        "ttNo": form_data.get("ttno"),
        "prpresidentNo": form_data.get("ppresno"),
        "firstViceNo": form_data.get("fviceno"),
        "secondViceNo": form_data.get("sviceno"),
        "thirdViceNo": form_data.get("tviceno"),
        "slog": form_data.get("slog"),
    }
    queryb = text(f"UPDATE lionsClubstaff set attrib = :attrib WHERE clubNo = :clubNo")
    await db.execute(queryb, {"attrib": 'XXXUPXXXUP', "clubNo": clubno})
    query = text(
        f"INSERT INTO lionsClubstaff (logPeriod,clubNo,presidentNo,secretNo,trNo,ltNo,ttNo,prpresidentNo,firstViceNo,secondViceNo,thirdViceNo,slog) values (:logPeriod,:clubNo,:presidentNo,:secretNo,:trNo,:ltNo,:ttNo,:prpresidentNo,:firstViceNo,:secondViceNo,:thirdViceNo,:slog)")
    await db.execute(query, data4update)
    await db.commit()
    return RedirectResponse(f"/clubStaff/{clubno}/{clubName}", status_code=303)


@app.post("/updatemystaff/{clubno}", response_class=HTMLResponse)
async def update_mystff(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    data4update = {
        "logPeriod": form_data.get("dutyyear"),
        "clubNo": clubno,
        "presidentNo": form_data.get("presno"),
        "secretNo": form_data.get("secrno"),
        "trNo": form_data.get("trsuno"),
        "ltNo": form_data.get("ltno"),
        "ttNo": form_data.get("ttno"),
        "prpresidentNo": form_data.get("ppresno"),
        "firstViceNo": form_data.get("fviceno"),
        "secondViceNo": form_data.get("sviceno"),
        "thirdViceNo": form_data.get("tviceno"),
        "slog": form_data.get("slog"),
    }
    queryb = text(f"UPDATE lionsClubstaff set attrib = :attrib WHERE clubNo = :clubNo")
    await db.execute(queryb, {"attrib": 'XXXUPXXXUP', "clubNo": clubno})
    query = text(
        f"INSERT INTO lionsClubstaff (logPeriod,clubNo,presidentNo,secretNo,trNo,ltNo,ttNo,prpresidentNo,firstViceNo,secondViceNo,thirdViceNo,slog) values (:logPeriod,:clubNo,:presidentNo,:secretNo,:trNo,:ltNo,:ttNo,:prpresidentNo,:firstViceNo,:secondViceNo,:thirdViceNo,:slog)")
    await db.execute(query, data4update)
    await db.commit()
    return RedirectResponse(f"/myclubStaff/{clubno}", status_code=303)


@app.post("/updatecirclestaff/{circleno}", response_class=HTMLResponse)
async def update_stff(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    form_data = await request.form()
    raw_data = {
        "logPeriod": form_data.get("dutyyear"),
        "circleNo": circleno,
        "presidentNo": form_data.get("presno"),
        "secretNo": form_data.get("secrno"),
        "trNo": form_data.get("trsuno"),
        "ltNo": form_data.get("ltno"),
        "ttNo": form_data.get("ttno"),
        "prpresidentNo": form_data.get("ppresno"),
        "firstViceNo": form_data.get("fviceno"),
        "secondViceNo": form_data.get("sviceno"),
        "thirdViceNo": form_data.get("tviceno"),
        "slog": form_data.get("slog"),
    }
    data4update = {
        key: value for key, value in raw_data.items()
        if value is not None and str(value).strip() != ""
    }
    queryb = text("UPDATE lionsCirclestaff SET attrib = :attrib WHERE circleNo = :circleNo")
    await db.execute(queryb, {"attrib": 'XXXUPXXXUP', "circleNo": circleno})
    columns = ", ".join(data4update.keys())
    placeholders = ", ".join([f":{key}" for key in data4update.keys()])
    insert_query_str = f"INSERT INTO lionsCirclestaff ({columns}) VALUES ({placeholders})"
    query = text(insert_query_str)
    await db.execute(query, data4update)
    await db.commit()
    return RedirectResponse(f"/circleStaff/{circleno}", status_code=303)


@app.get("/circleList", response_class=HTMLResponse)
async def circleList(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    user_Name = request.session.get("user_Name")
    user_Role = request.session.get("user_Role")
    user_region = request.session.get("user_Region")
    user_clubno = request.session.get("user_Clubno")
    if not user_No:
        return RedirectResponse(url="/")
    query = text(
        "SELECT DISTINCT lc.* FROM circleManager cm "
        "JOIN lionsCircle lc ON lc.circleNo = cm.circleNo "
        "WHERE cm.userNo = :userno AND COALESCE(cm.attrib, '') NOT LIKE :attpatt "
        "AND COALESCE(lc.circleType, '') <> :votoc "
        "AND COALESCE(lc.attrib, '') NOT LIKE :attpatt "
        "ORDER BY lc.circleNo"
    )
    result = await db.execute(
        query, {"userno": user_No, "attpatt": "%XXX%", "votoc": "VOTEC"}
    )
    circle_list = result.fetchall()
    return templates.TemplateResponse("admin/circleList.html",
                                      {"request": request, "user_No": user_No, "user_Name": user_Name,"user_Role": user_Role,
                                       "circle_list": circle_list, "user_region": user_region, "user_clubno": user_clubno})


@app.get("/circleManager", response_class=HTMLResponse)
async def circle_manager_list(
    request: Request,
    managerNo: int = 0,
    db: AsyncSession = Depends(get_db),
):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    if request.session.get("user_Role") != "ADMIN":
        raise HTTPException(status_code=403, detail="관리자만 써클 관리자를 지정할 수 있습니다.")

    users_result = await db.execute(text("""
        SELECT userNo, userId, userName
        FROM lionsUser
        WHERE userRole = 'USER'
        ORDER BY userName, userNo
    """))
    managers = users_result.fetchall()

    selected_manager = next((manager for manager in managers if manager[0] == managerNo), None)
    if selected_manager is None and managers:
        selected_manager = managers[0]

    circles_result = await db.execute(text("""
        SELECT circleNo, circleName, circleType
        FROM lionsCircle
        WHERE COALESCE(circleType, '') <> 'VOTEC'
          AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        ORDER BY circleNo
    """))
    circles = circles_result.fetchall()

    assigned_circle_nos = set()
    if selected_manager:
        assigned_result = await db.execute(text("""
            SELECT DISTINCT circleNo
            FROM circleManager
            WHERE userNo = :userNo
              AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        """), {"userNo": selected_manager[0]})
        assigned_circle_nos = {row[0] for row in assigned_result.fetchall()}

    return templates.TemplateResponse("admin/circleManager.html", {
        "request": request,
        "user_No": user_No,
        "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"),
        "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"),
        "managers": managers,
        "selected_manager": selected_manager,
        "circles": circles,
        "assigned_circle_nos": assigned_circle_nos,
    })


@app.post("/circleManager")
async def update_circle_manager(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    if request.session.get("user_Role") != "ADMIN":
        raise HTTPException(status_code=403, detail="관리자만 써클 관리자를 지정할 수 있습니다.")

    form_data = await request.form()
    try:
        manager_no = int(form_data.get("managerNo", ""))
        selected_circle_nos = list(dict.fromkeys(
            int(circle_no) for circle_no in form_data.getlist("circleNos")
        ))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="관리자 또는 써클 선택값이 올바르지 않습니다.")

    manager_result = await db.execute(text("""
        SELECT userNo
        FROM lionsUser
        WHERE userNo = :userNo AND userRole = 'USER'
    """), {"userNo": manager_no})
    if manager_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="USER 권한 계정을 찾을 수 없습니다.")

    if selected_circle_nos:
        valid_circles_query = text("""
            SELECT circleNo
            FROM lionsCircle
            WHERE circleNo IN :circleNos
              AND COALESCE(circleType, '') <> 'VOTEC'
              AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        """).bindparams(bindparam("circleNos", expanding=True))
        valid_circles_result = await db.execute(
            valid_circles_query, {"circleNos": selected_circle_nos}
        )
        valid_circle_nos = {row[0] for row in valid_circles_result.fetchall()}
        if valid_circle_nos != set(selected_circle_nos):
            raise HTTPException(status_code=400, detail="선택한 써클 중 할당할 수 없는 써클이 있습니다.")

    await db.execute(text("""
        UPDATE circleManager
        SET attrib = 'XXXUPXXXUP'
        WHERE userNo = :userNo
          AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"userNo": manager_no})

    for circle_no in selected_circle_nos:
        existing_result = await db.execute(text("""
            SELECT 1
            FROM circleManager
            WHERE userNo = :userNo AND circleNo = :circleNo
            LIMIT 1
        """), {"userNo": manager_no, "circleNo": circle_no})
        if existing_result.scalar_one_or_none() is not None:
            await db.execute(text("""
                UPDATE circleManager
                SET attrib = ''
                WHERE userNo = :userNo AND circleNo = :circleNo
            """), {"userNo": manager_no, "circleNo": circle_no})
        else:
            await db.execute(text("""
                INSERT INTO circleManager (userNo, circleNo)
                VALUES (:userNo, :circleNo)
            """), {"userNo": manager_no, "circleNo": circle_no})

    await db.commit()
    return RedirectResponse(f"/circleManager?managerNo={manager_no}", status_code=303)


@app.get("/clubCircle", response_class=HTMLResponse)
async def club_circle_list(
    request: Request,
    clubNo: int = 0,
    db: AsyncSession = Depends(get_db),
):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    if request.session.get("user_Role") != "ADMIN":
        raise HTTPException(status_code=403, detail="관리자만 클럽별 써클을 지정할 수 있습니다.")

    clubs_result = await db.execute(text("""
        SELECT lc.clubNo, lc.clubName, lc.regionNo
        FROM lionsClub lc
        WHERE COALESCE(lc.attrib, '') NOT LIKE '%XXX%'
        ORDER BY lc.regionNo, lc.clubName
    """))
    clubs = clubs_result.fetchall()

    selected_club = next((club for club in clubs if club[0] == clubNo), None)
    if selected_club is None and clubs:
        selected_club = clubs[0]

    circles_result = await db.execute(text("""
        SELECT circleNo, circleName, circleType
        FROM lionsCircle
        WHERE COALESCE(circleType, '') <> 'VOTEC'
          AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        ORDER BY circleNo
    """))
    circles = circles_result.fetchall()

    assigned_circle_nos = set()
    if selected_club:
        assigned_result = await db.execute(text("""
            SELECT DISTINCT circleNo
            FROM clubCircle
            WHERE clubNo = :clubNo
              AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        """), {"clubNo": selected_club[0]})
        assigned_circle_nos = {row[0] for row in assigned_result.fetchall()}

    return templates.TemplateResponse("admin/clubCircle.html", {
        "request": request,
        "user_No": user_No,
        "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"),
        "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"),
        "clubs": clubs,
        "selected_club": selected_club,
        "circles": circles,
        "assigned_circle_nos": assigned_circle_nos,
    })


@app.post("/clubCircle")
async def update_club_circle(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    if request.session.get("user_Role") != "ADMIN":
        raise HTTPException(status_code=403, detail="관리자만 클럽별 써클을 지정할 수 있습니다.")

    form_data = await request.form()
    try:
        club_no = int(form_data.get("clubNo", ""))
        selected_circle_nos = list(dict.fromkeys(
            int(circle_no) for circle_no in form_data.getlist("circleNos")
        ))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="클럽 또는 써클 선택값이 올바르지 않습니다.")

    club_result = await db.execute(text("""
        SELECT clubNo
        FROM lionsClub
        WHERE clubNo = :clubNo
    """), {"clubNo": club_no})
    if club_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="클럽을 찾을 수 없습니다.")

    if selected_circle_nos:
        valid_circles_query = text("""
            SELECT circleNo
            FROM lionsCircle
            WHERE circleNo IN :circleNos
              AND COALESCE(circleType, '') <> 'VOTEC'
              AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        """).bindparams(bindparam("circleNos", expanding=True))
        valid_circles_result = await db.execute(
            valid_circles_query, {"circleNos": selected_circle_nos}
        )
        valid_circle_nos = {row[0] for row in valid_circles_result.fetchall()}
        if valid_circle_nos != set(selected_circle_nos):
            raise HTTPException(status_code=400, detail="선택한 써클 중 할당할 수 없는 써클이 있습니다.")

    await db.execute(text("""
        UPDATE clubCircle
        SET attrib = 'XXXUPXXXUP'
        WHERE clubNo = :clubNo
          AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"clubNo": club_no})

    for circle_no in selected_circle_nos:
        existing_result = await db.execute(text("""
            SELECT 1
            FROM clubCircle
            WHERE clubNo = :clubNo AND circleNo = :circleNo
            LIMIT 1
        """), {"clubNo": club_no, "circleNo": circle_no})
        if existing_result.scalar_one_or_none() is not None:
            await db.execute(text("""
                UPDATE clubCircle
                SET attrib = '1000010000'
                WHERE clubNo = :clubNo AND circleNo = :circleNo
            """), {"clubNo": club_no, "circleNo": circle_no})
        else:
            await db.execute(text("""
                INSERT INTO clubCircle (clubNo, circleNo, attrib)
                VALUES (:clubNo, :circleNo, '1000010000')
            """), {"clubNo": club_no, "circleNo": circle_no})

    await db.commit()
    return RedirectResponse(f"/clubCircle?clubNo={club_no}", status_code=303)


@app.get("/editcircle/{circleno}", response_class=HTMLResponse)
async def editcircle(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    user_Name = request.session.get("user_Name")
    user_Role = request.session.get("user_Role")
    user_region = request.session.get("user_Region")
    user_clubno = request.session.get("user_Clubno")
    query = text("SELECT * FROM lionsCircle where circleNo = :circleNo and attrib not like :atts")
    result = await db.execute(query, {"circleNo": circleno, "atts": "%XXX%"})
    circledtl = result.fetchone()
    if not user_No:
        return RedirectResponse(url="/")
    return templates.TemplateResponse("admin/circleDetail.html",
                                      {"request": request, "user_No": user_No, "user_Name": user_Name,"user_Role": user_Role,
                                       "circledtl": circledtl, "user_region": user_region, "user_clubno": user_clubno})


# =========================================================
# [골프써클] 라운딩 시간표 관리 기능
# =========================================================

@app.get("/circleRounding/{circleno}", response_class=HTMLResponse)
async def circle_rounding_list(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    
    circledtl = await get_circledtl(circleno, db)
    if not circledtl:
        raise HTTPException(status_code=404, detail="써클을 찾을 수 없습니다.")

    query = text("""
        SELECT r.roundingNo, r.circleNo, r.roundingTitle, r.golfClubName, r.courseName,
               DATE_FORMAT(r.roundingDate, '%Y-%m-%d') AS roundingDate,
               TIME_FORMAT(r.roundingTime, '%H:%i') AS roundingTime,
               r.greenFee, r.isPublished,
               (SELECT COUNT(*) FROM circleRoundingTeam t WHERE t.roundingNo = r.roundingNo AND COALESCE(t.attrib, '') NOT LIKE '%XXX%') AS teamCount,
               (SELECT COUNT(*) FROM circleRoundingMember m WHERE m.roundingNo = r.roundingNo AND COALESCE(m.attrib, '') NOT LIKE '%XXX%') AS memberCount,
               COALESCE(r.roundStatus, 'READY') AS roundStatus,
               COALESCE(r.awardPublished, 'N') AS awardPublished
        FROM circleRounding r
        WHERE r.circleNo = :circleno AND COALESCE(r.attrib, '') NOT LIKE '%XXX%'
        ORDER BY r.roundingDate DESC, r.roundingNo DESC
    """)
    result = await db.execute(query, {"circleno": circleno})
    roundings = result.fetchall()

    return templates.TemplateResponse("admin/circleRoundingList.html", {
        "request": request,
        "user_No": user_No,
        "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"),
        "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"),
        "circledtl": circledtl,
        "roundings": roundings
    })


@app.get("/circleRoundingAdd/{circleno}", response_class=HTMLResponse)
async def circle_rounding_add(request: Request, circleno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    
    circledtl = await get_circledtl(circleno, db)
    if not circledtl:
        raise HTTPException(status_code=404, detail="써클을 찾을 수 없습니다.")
    
    cmembers = await get_circlememberlist(circleno, db)

    return templates.TemplateResponse("admin/circleRoundingEdit.html", {
        "request": request,
        "user_No": user_No,
        "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"),
        "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"),
        "circledtl": circledtl,
        "cmembers": cmembers,
        "rounding": None,
        "existing_teams_json": "[]"
    })


@app.get("/circleRoundingEdit/{circleno}/{roundingNo}", response_class=HTMLResponse)
async def circle_rounding_edit(request: Request, circleno: int, roundingNo: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    
    circledtl = await get_circledtl(circleno, db)
    if not circledtl:
        raise HTTPException(status_code=404, detail="써클을 찾을 수 없습니다.")
    
    cmembers = await get_circlememberlist(circleno, db)

    # 1. 라운딩 기본 정보 조회
    r_query = text("""
        SELECT roundingNo, circleNo, roundingTitle, golfClubName, courseName,
               DATE_FORMAT(roundingDate, '%Y-%m-%d') AS roundingDate,
               TIME_FORMAT(roundingTime, '%H:%i') AS roundingTime,
               greenFee, memo, isPublished
        FROM circleRounding
        WHERE roundingNo = :roundingNo AND circleNo = :circleno AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """)
    r_result = await db.execute(r_query, {"roundingNo": roundingNo, "circleno": circleno})
    rounding = r_result.fetchone()
    if not rounding:
        raise HTTPException(status_code=404, detail="해당 라운딩 정보를 찾을 수 없습니다.")

    # 2. 조 및 플레이어 목록 조회
    teams_query = text("""
        SELECT teamNo, roundingNo, teamOrder, teamName,
               TIME_FORMAT(teeTime, '%H:%i') AS teeTime,
               courseName, memo
        FROM circleRoundingTeam
        WHERE roundingNo = :roundingNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        ORDER BY teamOrder ASC, teamNo ASC
    """)
    t_result = await db.execute(teams_query, {"roundingNo": roundingNo})
    team_rows = t_result.fetchall()

    teams_data = []
    for t in team_rows:
        t_no = t[0]
        p_query = text("""
            SELECT rm.rmId, rm.teamNo, rm.roundingNo, rm.playerOrder, rm.memberNo, rm.memberName,
                   rm.clubName, rm.rankTitle, rm.handicap, rm.memo,
                   COALESCE(rm.memberMF, lm.memberMF, '') AS memberMF
            FROM circleRoundingMember rm
            LEFT JOIN lionsMember lm ON rm.memberNo = lm.memberNo
            WHERE rm.teamNo = :teamNo AND COALESCE(rm.attrib, '') NOT LIKE '%XXX%'
            ORDER BY rm.playerOrder ASC, rm.rmId ASC
        """)
        p_result = await db.execute(p_query, {"teamNo": t_no})
        p_rows = p_result.fetchall()
        players = [{
            "rmId": p[0],
            "playerOrder": p[3],
            "memberNo": p[4],
            "memberName": p[5],
            "clubName": p[6] or "",
            "rankTitle": p[7] or "",
            "handicap": p[8] or "",
            "memo": p[9] or "",
            "memberMF": p[10] or ""
        } for p in p_rows]

        teams_data.append({
            "teamNo": t[0],
            "teamOrder": t[2],
            "teamName": t[3],
            "teeTime": t[4] or "",
            "courseName": t[5] or "",
            "memo": t[6] or "",
            "players": players
        })

    return templates.TemplateResponse("admin/circleRoundingEdit.html", {
        "request": request,
        "user_No": user_No,
        "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"),
        "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"),
        "circledtl": circledtl,
        "cmembers": cmembers,
        "rounding": rounding,
        "existing_teams_json": json.dumps(teams_data, ensure_ascii=False)
    })


@app.post("/circleRoundingSave")
async def circle_rounding_save(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)
    
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"status": "error", "message": "잘못된 데이터 형식입니다."}, status_code=400)
    
    rounding_no = data.get("roundingNo", 0)
    circle_no = data.get("circleNo")
    rounding_title = data.get("roundingTitle")
    golf_club_name = data.get("golfClubName")
    course_name = data.get("courseName")
    rounding_date = data.get("roundingDate")
    rounding_time = data.get("roundingTime")
    green_fee = data.get("greenFee")
    memo = data.get("memo")
    is_published = data.get("isPublished", "Y")
    teams = data.get("teams", [])

    if not circle_no or not rounding_title or not golf_club_name or not rounding_date or not rounding_time:
        return JSONResponse({"status": "error", "message": "필수 입력 항목이 누락되었습니다."}, status_code=400)

    try:
        if rounding_no and int(rounding_no) > 0:
            # 1. Update existing rounding
            up_query = text("""
                UPDATE circleRounding
                SET roundingTitle = :roundingTitle,
                    golfClubName = :golfClubName,
                    courseName = :courseName,
                    roundingDate = :roundingDate,
                    roundingTime = :roundingTime,
                    greenFee = :greenFee,
                    memo = :memo,
                    isPublished = :isPublished,
                    modDate = CURRENT_TIMESTAMP
                WHERE roundingNo = :roundingNo AND circleNo = :circleNo
            """)
            await db.execute(up_query, {
                "roundingNo": rounding_no,
                "circleNo": circle_no,
                "roundingTitle": rounding_title,
                "golfClubName": golf_club_name,
                "courseName": course_name,
                "roundingDate": rounding_date,
                "roundingTime": rounding_time,
                "greenFee": green_fee,
                "memo": memo,
                "isPublished": is_published
            })
            target_rounding_no = int(rounding_no)
        else:
            # 2. Insert new rounding
            ins_query = text("""
                INSERT INTO circleRounding (
                    circleNo, roundingTitle, golfClubName, courseName,
                    roundingDate, roundingTime, greenFee, memo, isPublished
                ) VALUES (
                    :circleNo, :roundingTitle, :golfClubName, :courseName,
                    :roundingDate, :roundingTime, :greenFee, :memo, :isPublished
                )
            """)
            await db.execute(ins_query, {
                "circleNo": circle_no,
                "roundingTitle": rounding_title,
                "golfClubName": golf_club_name,
                "courseName": course_name,
                "roundingDate": rounding_date,
                "roundingTime": rounding_time,
                "greenFee": green_fee,
                "memo": memo,
                "isPublished": is_published
            })
            res_id = await db.execute(text("SELECT LAST_INSERT_ID()"))
            target_rounding_no = res_id.scalar_one()

        # 2. 기존 스코어/시상 데이터 백업 (선수명/memberNo 기준, 재설정 시 유실 방지)
        prev_scores_res = await db.execute(text("""
            SELECT memberNo, memberName, grossScore, netScore, ranking, awardName, awardPrize, scoreMemo
            FROM circleRoundingMember
            WHERE roundingNo = :roundingNo AND (grossScore IS NOT NULL OR awardName IS NOT NULL)
        """), {"roundingNo": target_rounding_no})
        prev_score_map = {}
        for r in prev_scores_res.fetchall():
            m_key = f"m_{r[0]}" if r[0] else f"name_{r[1]}"
            prev_score_map[m_key] = {
                "grossScore": r[2], "netScore": r[3], "ranking": r[4],
                "awardName": r[5], "awardPrize": r[6], "scoreMemo": r[7]
            }

        # 기존 조 및 멤버 삭제 후 재생성 (Clean sync)
        await db.execute(text("DELETE FROM circleRoundingMember WHERE roundingNo = :roundingNo"), {"roundingNo": target_rounding_no})
        await db.execute(text("DELETE FROM circleRoundingTeam WHERE roundingNo = :roundingNo"), {"roundingNo": target_rounding_no})

        # 조 및 플레이어 저장
        for t_idx, t in enumerate(teams):
            team_order = t.get("teamOrder", t_idx + 1)
            team_name = t.get("teamName", f"{team_order}조")
            tee_time = t.get("teeTime") or None
            c_name = t.get("courseName") or None
            t_memo = t.get("memo") or None

            t_ins = text("""
                INSERT INTO circleRoundingTeam (roundingNo, teamOrder, teamName, teeTime, courseName, memo)
                VALUES (:roundingNo, :teamOrder, :teamName, :teeTime, :courseName, :memo)
            """)
            await db.execute(t_ins, {
                "roundingNo": target_rounding_no,
                "teamOrder": team_order,
                "teamName": team_name,
                "teeTime": tee_time,
                "courseName": c_name,
                "memo": t_memo
            })
            t_res = await db.execute(text("SELECT LAST_INSERT_ID()"))
            new_team_no = t_res.scalar_one()

            players = t.get("players", [])
            for p_idx, p in enumerate(players):
                p_name = p.get("memberName")
                if not p_name:
                    continue
                m_no = p.get("memberNo")
                m_mf = p.get("memberMF")
                if not m_mf and m_no:
                    try:
                        mf_res = await db.execute(text("SELECT memberMF FROM lionsMember WHERE memberNo = :mno"), {"mno": m_no})
                        mf_val = mf_res.scalar_one_or_none()
                        if mf_val:
                            m_mf = mf_val
                    except Exception:
                        pass

                m_key = f"m_{m_no}" if m_no else f"name_{p_name}"
                backed = prev_score_map.get(m_key, {})
                gross_sc = p.get("grossScore", backed.get("grossScore"))
                net_sc = p.get("netScore", backed.get("netScore"))
                rank_val = p.get("ranking", backed.get("ranking"))
                aw_name = p.get("awardName", backed.get("awardName"))
                aw_prize = p.get("awardPrize", backed.get("awardPrize"))
                sc_memo = p.get("scoreMemo", backed.get("scoreMemo"))

                p_ins = text("""
                    INSERT INTO circleRoundingMember (
                        teamNo, roundingNo, playerOrder, memberNo, memberName, clubName, rankTitle, memberMF,
                        handicap, grossScore, netScore, ranking, awardName, awardPrize, scoreMemo, memo
                    ) VALUES (
                        :teamNo, :roundingNo, :playerOrder, :memberNo, :memberName, :clubName, :rankTitle, :memberMF,
                        :handicap, :grossScore, :netScore, :ranking, :awardName, :awardPrize, :scoreMemo, :memo
                    )
                """)
                await db.execute(p_ins, {
                    "teamNo": new_team_no,
                    "roundingNo": target_rounding_no,
                    "playerOrder": p.get("playerOrder", p_idx + 1),
                    "memberNo": m_no,
                    "memberName": p_name,
                    "clubName": p.get("clubName"),
                    "rankTitle": p.get("rankTitle"),
                    "memberMF": m_mf,
                    "handicap": p.get("handicap"),
                    "grossScore": gross_sc,
                    "netScore": net_sc,
                    "ranking": rank_val,
                    "awardName": aw_name,
                    "awardPrize": aw_prize,
                    "scoreMemo": sc_memo,
                    "memo": p.get("memo")
                })

        await db.commit()
        return JSONResponse({"status": "success", "roundingNo": target_rounding_no})

    except Exception as e:
        await db.rollback()
        print("circle_rounding_save error:", e)
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@app.post("/circleRoundingDelete/{circleno}/{roundingNo}")
async def circle_rounding_delete(request: Request, circleno: int, roundingNo: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    
    # Soft delete
    await db.execute(text("""
        UPDATE circleRounding
        SET attrib = 'XXXDELXXX'
        WHERE roundingNo = :roundingNo AND circleNo = :circleno
    """), {"roundingNo": roundingNo, "circleno": circleno})
    await db.commit()

    return RedirectResponse(f"/circleRounding/{circleno}", status_code=303)


@app.get("/circleRoundingScore/{circleno}/{roundingNo}", response_class=HTMLResponse)
async def circle_rounding_score(request: Request, circleno: int, roundingNo: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    
    circledtl = await get_circledtl(circleno, db)
    if not circledtl:
        raise HTTPException(status_code=404, detail="써클을 찾을 수 없습니다.")
    
    # 1. 라운딩 기본 정보 조회
    r_query = text("""
        SELECT roundingNo, circleNo, roundingTitle, golfClubName, courseName,
               DATE_FORMAT(roundingDate, '%Y-%m-%d') AS roundingDate,
               TIME_FORMAT(roundingTime, '%H:%i') AS roundingTime,
               greenFee, memo, isPublished,
               COALESCE(roundStatus, 'READY') AS roundStatus,
               COALESCE(awardPublished, 'N') AS awardPublished,
               awardMemo
        FROM circleRounding
        WHERE roundingNo = :roundingNo AND circleNo = :circleno AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """)
    r_result = await db.execute(r_query, {"roundingNo": roundingNo, "circleno": circleno})
    rounding = r_result.fetchone()
    if not rounding:
        raise HTTPException(status_code=404, detail="해당 라운딩 정보를 찾을 수 없습니다.")

    # 2. 전체 참가자 목록 (조 순서, 슬롯 순서)
    p_query = text("""
        SELECT rm.rmId, rm.teamNo, t.teamName, t.teeTime, t.courseName,
               rm.playerOrder, rm.memberNo, rm.memberName, rm.clubName, rm.rankTitle,
               COALESCE(rm.memberMF, lm.memberMF, '') AS memberMF,
               rm.handicap, rm.grossScore, rm.netScore, rm.ranking,
               rm.awardName, rm.awardPrize, rm.scoreMemo
        FROM circleRoundingMember rm
        JOIN circleRoundingTeam t ON rm.teamNo = t.teamNo
        LEFT JOIN lionsMember lm ON rm.memberNo = lm.memberNo
        WHERE rm.roundingNo = :roundingNo AND COALESCE(rm.attrib, '') NOT LIKE '%XXX%'
        ORDER BY t.teamOrder ASC, rm.playerOrder ASC, rm.rmId ASC
    """)
    p_result = await db.execute(p_query, {"roundingNo": roundingNo})
    players = [dict(row._mapping) for row in p_result.fetchall()]

    return templates.TemplateResponse("admin/circleRoundingScore.html", {
        "request": request,
        "user_No": user_No,
        "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"),
        "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"),
        "circledtl": circledtl,
        "rounding": dict(rounding._mapping),
        "players": players
    })


@app.post("/circleRoundingScoreSave")
async def circle_rounding_score_save(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)
    
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"status": "error", "message": "잘못된 데이터 형식입니다."}, status_code=400)
    
    rounding_no = data.get("roundingNo")
    circle_no = data.get("circleNo")
    round_status = data.get("roundStatus", "READY")
    award_published = data.get("awardPublished", "N")
    award_memo = data.get("awardMemo", "")
    scores = data.get("scores", [])

    if not rounding_no:
        return JSONResponse({"status": "error", "message": "라운딩 번호가 누락되었습니다."}, status_code=400)

    try:
        # 1. 라운딩 상태 업데이트
        await db.execute(text("""
            UPDATE circleRounding
            SET roundStatus = :roundStatus,
                awardPublished = :awardPublished,
                awardMemo = :awardMemo,
                modDate = CURRENT_TIMESTAMP
            WHERE roundingNo = :roundingNo
        """), {
            "roundStatus": round_status,
            "awardPublished": award_published,
            "awardMemo": award_memo,
            "roundingNo": rounding_no
        })

        # 2. 각 참가자 스코어 및 시상 정보 업데이트
        for s in scores:
            rm_id = s.get("rmId")
            if not rm_id:
                continue
            gross = s.get("grossScore")
            gross = int(gross) if (gross is not None and str(gross).strip() != "") else None

            net = s.get("netScore")
            net = float(net) if (net is not None and str(net).strip() != "") else None

            ranking = s.get("ranking")
            ranking = int(ranking) if (ranking is not None and str(ranking).strip() != "") else None

            handicap = s.get("handicap")
            award_name = (s.get("awardName") or "").strip() or None
            award_prize = (s.get("awardPrize") or "").strip() or None
            score_memo = (s.get("scoreMemo") or "").strip() or None

            await db.execute(text("""
                UPDATE circleRoundingMember
                SET grossScore = :grossScore,
                    netScore = :netScore,
                    ranking = :ranking,
                    handicap = :handicap,
                    awardName = :awardName,
                    awardPrize = :awardPrize,
                    scoreMemo = :scoreMemo
                WHERE rmId = :rmId AND roundingNo = :roundingNo
            """), {
                "grossScore": gross,
                "netScore": net,
                "ranking": ranking,
                "handicap": handicap,
                "awardName": award_name,
                "awardPrize": award_prize,
                "scoreMemo": score_memo,
                "rmId": rm_id,
                "roundingNo": rounding_no
            })

        await db.commit()
        return JSONResponse({"status": "success", "message": "스코어 및 시상 기록이 성공적으로 저장되었습니다."})

    except Exception as e:
        await db.rollback()
        print("circle_rounding_score_save error:", e)
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@app.post("/circleRoundingScoreOcr")
async def circle_rounding_score_ocr(
    request: Request,
    roundingNo: int = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db)
):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)

    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not gemini_api_key:
        return JSONResponse({
            "status": "fallback_client_ocr",
            "message": "서버에 GEMINI_API_KEY가 설정되어 있지 않아 브라우저 OCR 모드로 전환합니다."
        })

    try:
        raw_bytes = await file.read()
        if not raw_bytes:
            return JSONResponse({"status": "error", "message": "빈 이미지 파일입니다."}, status_code=400)

        # Pillow로 이미지 최적화 (최대 1600px, JPEG 변환)
        img = Image.open(io.BytesIO(raw_bytes))
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        max_dim = 1600
        if max(img.size) > max_dim:
            img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        img_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

        # 등록된 참가자 명단 조회 (오인식 방지를 위한 힌트 제공)
        p_res = await db.execute(text("""
            SELECT memberName
            FROM circleRoundingMember
            WHERE roundingNo = :roundingNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        """), {"roundingNo": roundingNo})
        player_names = [r[0] for r in p_res.fetchall() if r[0]]
        names_hint = ", ".join(player_names) if player_names else "없음"

        prompt = f"""당신은 골프 대회 성적표(스마트스코어 스크린샷 또는 골프장 스코어카드/순위표) 이미지에서 참가자별 성적 데이터를 정확히 추출하는 도우미입니다.

[참고: 현재 라운딩 등록 참가자 명단]
{names_hint}

이미지에서 읽을 수 있는 모든 선수의 성적 데이터를 아래 JSON 배열 형식으로만 출력하세요. 마크다운 코드블록(```json 등) 없이 순수 JSON 배열만 반환하세요.
각 항목 필드:
- "name": 선수 성명 (문자열, 위 참고 명단과 유사한 이름이 있으면 해당 한글 이름으로 보정, 성명 뒤 'L'은 제외)
- "grossScore": 그로스/총타수 (정수, 없으면 null)
- "handicap": 핸디캡 (숫자 또는 소수, 없으면 null)
- "netScore": 네트 점수 (숫자 또는 소수, 없으면 null)
- "ranking": 순위 (정수, 없으면 null)
- "awardName": 시상명 (예: 우승, 준우승, 메달리스트, 롱기스트, 니어리스트, 행운상 등이 표기된 경우 문자열, 없으면 "")
- "scoreMemo": 기타 비고/기록(예: 260m, 1.2m, 버디 수 등, 없으면 "")
"""

        api_url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gemini_api_key}"
        payload = {
            "contents": [{
                "parts": [
                    {"text": prompt},
                    {"inline_data": {"mime_type": "image/jpeg", "data": img_b64}}
                ]
            }],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json"
            }
        }

        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(api_url, json=payload)

        if resp.status_code != 200:
            return JSONResponse({
                "status": "error",
                "message": f"Gemini API 호출 오류 ({resp.status_code}): {resp.text[:200]}"
            }, status_code=500)

        res_json = resp.json()
        text_out = res_json["candidates"][0]["content"]["parts"][0]["text"].strip()
        # 혹시 코드블록이 포함된 경우 제거
        text_out = re.sub(r"^```(?:json)?\s*", "", text_out)
        text_out = re.sub(r"\s*```$", "", text_out)
        parsed_rows = json.loads(text_out)

        return JSONResponse({
            "status": "success",
            "engine": "gemini",
            "rows": parsed_rows
        })

    except Exception as e:
        print("circle_rounding_score_ocr error:", e)
        return JSONResponse({"status": "error", "message": f"이미지 분석 중 오류: {str(e)}"}, status_code=500)


@app.get("/circleRoundingView/{roundingNo}", response_class=HTMLResponse)
@app.get("/RoundingView/{roundingNo}", response_class=HTMLResponse)
async def circle_rounding_view(request: Request, roundingNo: int, db: AsyncSession = Depends(get_db)):
    # 1. 라운딩 정보 & 써클명 조회
    query = text("""
        SELECT r.roundingNo, r.circleNo, r.roundingTitle, r.golfClubName, r.courseName,
               r.roundingDate,
               TIME_FORMAT(r.roundingTime, '%H:%i') AS roundingTime,
               r.greenFee, r.memo, r.isPublished,
               COALESCE(r.roundStatus, 'READY') AS roundStatus,
               COALESCE(r.awardPublished, 'N') AS awardPublished,
               r.awardMemo,
               c.circleName
        FROM circleRounding r
        JOIN lionsCircle c ON r.circleNo = c.circleNo
        WHERE r.roundingNo = :roundingNo AND COALESCE(r.attrib, '') NOT LIKE '%XXX%'
    """)
    result = await db.execute(query, {"roundingNo": roundingNo})
    row = result.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="게시된 라운딩 시간표를 찾을 수 없습니다.")
    
    rounding_dict = dict(row._mapping)

    # 한국어 요일 포맷팅 (예: 2026년 11월 10일(화))
    r_date = rounding_dict.get("roundingDate")
    day_kor_names = ["월", "화", "수", "목", "금", "토", "일"]
    rounding_date_kor = ""
    if r_date:
        if isinstance(r_date, (dt.date, dt.datetime)):
            d_weekday = day_kor_names[r_date.weekday()]
            rounding_date_kor = f"{r_date.year}년 {r_date.month}월 {r_date.day}일({d_weekday})"
        else:
            try:
                dt_obj = dt.datetime.strptime(str(r_date)[:10], "%Y-%m-%d").date()
                d_weekday = day_kor_names[dt_obj.weekday()]
                rounding_date_kor = f"{dt_obj.year}년 {dt_obj.month}월 {dt_obj.day}일({d_weekday})"
            except Exception:
                rounding_date_kor = str(r_date)
    rounding_dict["roundingDateKor"] = rounding_date_kor

    # 2. 조 및 플레이어 조회
    teams_query = text("""
        SELECT teamNo, roundingNo, teamOrder, teamName,
               TIME_FORMAT(teeTime, '%H:%i') AS teeTime,
               courseName, memo
        FROM circleRoundingTeam
        WHERE roundingNo = :roundingNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        ORDER BY teamOrder ASC, teamNo ASC
    """)
    t_result = await db.execute(teams_query, {"roundingNo": roundingNo})
    team_rows = t_result.fetchall()

    teams_data = []
    all_players = []
    total_players = 0
    for t in team_rows:
        t_no = t[0]
        p_query = text("""
            SELECT rm.rmId, rm.playerOrder, rm.memberNo, rm.memberName, rm.clubName, rm.rankTitle, rm.handicap, rm.memo,
                   COALESCE(rm.memberMF, lm.memberMF, '') AS memberMF,
                   rm.grossScore, rm.netScore, rm.ranking, rm.awardName, rm.awardPrize, rm.scoreMemo
            FROM circleRoundingMember rm
            LEFT JOIN lionsMember lm ON rm.memberNo = lm.memberNo
            WHERE rm.teamNo = :teamNo AND COALESCE(rm.attrib, '') NOT LIKE '%XXX%'
            ORDER BY rm.playerOrder ASC, rm.rmId ASC
        """)
        p_result = await db.execute(p_query, {"teamNo": t_no})
        p_rows = p_result.fetchall()
        players = []
        for p in p_rows:
            p_name = p[3] or ""
            p_mf = (p[8] or "").strip()
            is_female = (p_mf.upper() == 'F' or p_mf == '여')
            is_lions = bool(p[2])
            # Lions 회원 표시: 이름 끝이 'L'로 끝나지 않고 Lions 회원이면 L 표기 지원
            display_name = p_name
            if is_lions and not display_name.endswith('L'):
                display_name = f"{display_name}L"
            p_obj = {
                "rmId": p[0],
                "playerOrder": p[1],
                "memberNo": p[2],
                "memberName": display_name,
                "rawName": p_name,
                "clubName": p[4] or "",
                "rankTitle": p[5] or "",
                "handicap": p[6] or "",
                "memo": p[7] or "",
                "memberMF": p_mf,
                "isFemale": is_female,
                "isLions": is_lions,
                "grossScore": p[9],
                "netScore": float(p[10]) if p[10] is not None else None,
                "ranking": p[11],
                "awardName": p[12] or "",
                "awardPrize": p[13] or "",
                "scoreMemo": p[14] or ""
            }
            players.append(p_obj)
            all_players.append(p_obj)
        total_players += len(players)

        teams_data.append({
            "teamNo": t[0],
            "teamOrder": t[2],
            "teamName": t[3],
            "teeTime": t[4] or "",
            "courseName": t[5] or "",
            "memo": t[6] or "",
            "players": players
        })

    # 3. 코스별 병렬 매트릭스 그리드 데이터 생성 (이미지 양식 대응)
    course_list = []
    course_teams_map = {}
    for t in teams_data:
        c_name = (t["courseName"] or "").strip()
        if not c_name:
            c_name = (rounding_dict.get("courseName") or "").strip() or "코스"
        if c_name not in course_teams_map:
            course_list.append(c_name)
            course_teams_map[c_name] = []
        course_teams_map[c_name].append(t)

    if not course_list:
        course_list = ["코스"]
        course_teams_map["코스"] = []

    max_rows = max([len(course_teams_map[c]) for c in course_list], default=0)
    matrix_rows = []
    for r_idx in range(max_rows):
        row_courses = []
        for c in course_list:
            c_teams = course_teams_map[c]
            if r_idx < len(c_teams):
                team = c_teams[r_idx]
                team_players = team["players"]
                padded_players = []
                for p_i in range(4):
                    if p_i < len(team_players):
                        p = team_players[p_i]
                        padded_players.append({
                            "name": p["memberName"],
                            "isFemale": p["isFemale"],
                            "isLions": p["isLions"],
                            "clubName": p.get("clubName", ""),
                            "rankTitle": p.get("rankTitle", ""),
                            "handicap": p.get("handicap", ""),
                            "awardName": p.get("awardName", "")
                        })
                    else:
                        padded_players.append({
                            "name": "",
                            "isFemale": False,
                            "isLions": False,
                            "clubName": "",
                            "rankTitle": "",
                            "handicap": "",
                            "awardName": ""
                        })
                row_courses.append({
                    "courseName": c,
                    "hasTeam": True,
                    "teamName": team["teamName"],
                    "teeTime": team["teeTime"],
                    "players": padded_players
                })
            else:
                row_courses.append({
                    "courseName": c,
                    "hasTeam": False,
                    "teamName": "",
                    "teeTime": "",
                    "players": [{"name": "", "isFemale": False, "isLions": False, "clubName": "", "rankTitle": "", "handicap": "", "awardName": ""} for _ in range(4)]
                })
        matrix_rows.append(row_courses)

    # 4. 시상 목록 및 순위표(Leaderboard) 데이터 구축
    awards_list = [p for p in all_players if p.get("awardName")]
    
    # 순위표 대상: 스코어 또는 순위 또는 시상이 등록된 선수
    leaderboard = [p for p in all_players if (p.get("grossScore") is not None or p.get("ranking") is not None or p.get("netScore") is not None or p.get("awardName"))]
    leaderboard.sort(key=lambda x: (
        x.get("ranking") if x.get("ranking") is not None else 9999,
        x.get("netScore") if x.get("netScore") is not None else 9999,
        x.get("grossScore") if x.get("grossScore") is not None else 9999
    ))

    has_scores = any(p.get("grossScore") is not None for p in all_players)
    has_awards = len(awards_list) > 0

    user_No = request.session.get("user_No")
    user_Role = request.session.get("user_Role")
    is_logged_in = bool(user_No)
    can_edit = bool(user_No and user_Role in ["ADMIN", "USER", "CUSER"])

    return templates.TemplateResponse("board/circleRoundingView.html", {
        "request": request,
        "rounding": rounding_dict,
        "circle_name": rounding_dict.get("circleName", "골프동호회"),
        "circle_no": rounding_dict.get("circleNo"),
        "rounding_date_kor": rounding_date_kor,
        "courses": course_list,
        "matrix_rows": matrix_rows,
        "teams": teams_data,
        "total_players": total_players,
        "is_logged_in": is_logged_in,
        "can_edit": can_edit,
        "leaderboard": leaderboard,
        "awards_list": awards_list,
        "has_scores": has_scores,
        "has_awards": has_awards,
        "round_status": rounding_dict.get("roundStatus", "READY"),
        "award_published": rounding_dict.get("awardPublished", "N"),
        "award_memo": rounding_dict.get("awardMemo", "")
    })


@app.get("/regionList", response_class=HTMLResponse)
async def dictList(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    user_Name = request.session.get("user_Name")
    user_Role = request.session.get("user_Role")
    user_region = request.session.get("user_Region")
    user_clubno = request.session.get("user_Clubno")
    region_list = await get_regionlist(db)
    if not user_No:
        return RedirectResponse(url="/")
    return templates.TemplateResponse("admin/regionList.html",
                                      {"request": request, "user_No": user_No, "user_Name": user_Name,"user_Role": user_Role,
                                       "region_list": region_list, "user_region": user_region, "user_clubno": user_clubno})


@app.get("/birthday_list", response_class=HTMLResponse)
async def birthday_list_default(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    user_Role = request.session.get("user_Role")
    user_clubno = request.session.get("user_Clubno") or 0
    if user_Role == "ADMIN" and int(user_clubno) == 0:
        club_list = await get_clublist(db)
        first_club = next((c[0] for c in club_list if c[0] != 0), 0)
        return RedirectResponse(url=f"/birthday_list/{first_club}", status_code=303)
    return RedirectResponse(url=f"/birthday_list/{user_clubno}", status_code=303)


@app.get("/birthday_list/{clubno}", response_class=HTMLResponse)
async def birthday_list(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    user_Role = request.session.get("user_Role")
    user_clubno = request.session.get("user_Clubno")
    if not user_No:
        return RedirectResponse(url="/")
    if user_Role != "ADMIN" and int(user_clubno or 0) != clubno:
        raise HTTPException(status_code=403, detail="소속 클럽의 생일자만 조회할 수 있습니다.")

    current_year = date.today().year
    start_date = f"{current_year}-01-01"
    end_date = f"{current_year}-12-31"
    try:
        birthdays = await get_upcoming_birthdays(db, start_date, end_date, clubno)
    except Exception as e:
        print(f"생일자 목록 조회 오류: {e}")
        birthdays = []

    club_list = await get_clublist(db) if user_Role == "ADMIN" else []

    return templates.TemplateResponse(
        name="myclub/birthday_list.html",
        context={
            "request": request,
            "birthday_list": birthdays,
            "clubno": clubno,
            "club_list": club_list,
            "user_No": user_No,
            "user_Name": request.session.get("user_Name"),
            "user_Role": user_Role,
            "user_region": request.session.get("user_Region"),
            "user_clubno": user_clubno,
            "sent_count": request.query_params.get("sent"),
        },
    )


@app.post("/send_birthday_message/{clubno}")
async def send_birthday_message(request: Request, clubno: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    user_Role = request.session.get("user_Role")
    user_clubno = request.session.get("user_Clubno")
    if not user_No:
        return RedirectResponse(url="/")
    if user_Role != "ADMIN" and int(user_clubno or 0) != clubno:
        raise HTTPException(status_code=403, detail="소속 클럽의 회원에게만 발송할 수 있습니다.")

    form_data = await request.form()
    selected_members = form_data.get("selected_members", "")
    try:
        member_numbers = list(dict.fromkeys(
            int(value.strip()) for value in selected_members.split(",") if value.strip()
        ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="잘못된 회원 번호가 포함되어 있습니다.") from exc

    if not member_numbers:
        raise HTTPException(status_code=400, detail="메시지를 발송할 회원을 선택해주세요.")

    current_year = date.today().year
    birthdays = await get_upcoming_birthdays(
        db, f"{current_year}-01-01", f"{current_year}-12-31", clubno
    )
    eligible_members = {int(birthday["memberNo"]) for birthday in birthdays}
    name_map = {int(birthday["memberNo"]): birthday["memberName"] for birthday in birthdays}
    if any(memberno not in eligible_members for memberno in member_numbers):
        raise HTTPException(status_code=400, detail="선택 목록에 해당 클럽의 생일자가 아닌 회원이 포함되어 있습니다.")

    message = form_data.get("birthday_message", "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="생일 축하 메시지를 입력해주세요.")

    for memberno in member_numbers:
        member_name = name_map.get(memberno, "")
        personalized_body = message.replace("{회원명}", member_name)
        await send_fcm_topic_notice_member(
            memberno=memberno,
            title="생신 축하",
            body=personalized_body,
        )

    return RedirectResponse(f"/birthday_list/{clubno}?sent={len(member_numbers)}", status_code=303)



@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/")


class RequestMessage(BaseModel):
    memberNo: str
    message: str

@app.get("/privacy", response_class=HTMLResponse)
async def privacy(request: Request):
    return templates.TemplateResponse("privacy/privacy.htm", {"request": request})

@app.get("/privacy2", response_class=HTMLResponse)
async def privacy2(request: Request):
    return templates.TemplateResponse("privacy/privacy.htm", {"request": request})


@app.exception_handler(StarletteHTTPException)
async def custom_404_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404:
        return templates.TemplateResponse(
            "/error/errorInfo.html",
            {"request": request, "error_message": "페이지를 찾을 수 없습니다."},
            status_code=404,
        )
    if exc.status_code == 500:
        return templates.TemplateResponse(
            "/error/errorInfo.html",
            {"request": request, "error_message": "시스템 내부 에러 발생."},
            status_code=500,
        )
    return HTMLResponse(
        content=f"<h1>{exc.status_code} - {exc.detail}</h1>",
        status_code=exc.status_code,
    )

@app.get("/contactus", response_class=HTMLResponse)
async def contactus(request: Request):
    return templates.TemplateResponse("help/contactus.html", {"request": request})


# ==========================================
# 시스템 사용자(lionsUser) 관리 (ADMIN 전용)
# ==========================================
def is_super_admin(request: Request) -> bool:
    """통합관리자 여부 확인 (userRole == 'ADMIN' 이고 defaultRegion == 0)"""
    return (
        request.session.get("user_Role") == "ADMIN"
        and int(request.session.get("user_Region") or 0) == 0
    )


@app.get("/userList", response_class=HTMLResponse)
async def user_list_page(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    user_Role = request.session.get("user_Role")
    if not user_No:
        return RedirectResponse(url="/")
    if not is_super_admin(request):
        raise HTTPException(status_code=403, detail="통합관리자만 접근할 수 있습니다.")

    users_res = await db.execute(text("""
        SELECT u.userNo, u.userId, u.userName, u.userRole, u.userMphone,
               u.defaultRegion, u.defaultClubno,
               DATE_FORMAT(u.loginDate, '%Y-%m-%d %H:%i') AS loginDate,
               c.clubName,
               ci.circleName
        FROM lionsUser u
        LEFT JOIN lionsClub c ON u.userRole != 'CUSER' AND u.defaultClubno = c.clubNo
        LEFT JOIN lionsCircle ci ON u.userRole = 'CUSER' AND u.defaultClubno = ci.circleNo
        WHERE COALESCE(u.attrib, '') NOT LIKE '%XXX%'
        ORDER BY CASE
                     WHEN u.userRole = 'ADMIN' AND COALESCE(u.defaultRegion, 0) = 0 THEN 0
                     WHEN u.userRole = 'ADMIN' AND COALESCE(u.defaultRegion, 0) > 0 THEN 1
                     WHEN u.userRole = 'USER' THEN 2
                     ELSE 3
                 END,
                 u.defaultRegion ASC, u.userNo ASC
    """))
    users = [dict(r._mapping) for r in users_res.fetchall()]

    region_list = await get_regionlist(db)
    club_list = await get_clublist(db)
    circle_list = await get_circlelist(db)

    return templates.TemplateResponse("admin/userList.html", {
        "request": request,
        "user_No": user_No,
        "user_Name": request.session.get("user_Name"),
        "user_Role": user_Role,
        "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"),
        "users": users,
        "region_list": region_list,
        "club_list": club_list,
        "circle_list": circle_list
    })


@app.post("/userAdd")
async def user_add(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No or not is_super_admin(request):
        return JSONResponse({"status": "error", "message": "통합관리자만 사용자를 추가할 수 있습니다."}, status_code=403)

    data = await request.json()
    user_id = (data.get("userId") or "").strip()
    user_name = (data.get("userName") or "").strip()
    user_pw = data.get("userPassword") or ""
    role = (data.get("userRole") or "USER").strip()
    mphone = (data.get("userMphone") or "").strip()
    def_region = int(data.get("defaultRegion") or 0)
    def_club = int(data.get("defaultClubno") or 0)

    if not user_id or not user_name or not user_pw:
        return JSONResponse({"status": "error", "message": "아이디, 성명, 비밀번호는 필수입니다."}, status_code=400)

    chk = await db.execute(text("""
        SELECT userNo FROM lionsUser
        WHERE userId = :uid AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"uid": user_id})
    if chk.fetchone():
        return JSONResponse({"status": "error", "message": "이미 사용 중인 아이디입니다."}, status_code=400)

    hashed_pw = get_password_hash(user_pw)
    await db.execute(text("""
        INSERT INTO lionsUser (userId, userName, userPassword, userRole, userMphone, defaultRegion, defaultClubno, attrib)
        VALUES (:userId, :userName, :userPassword, :userRole, :userMphone, :defaultRegion, :defaultClubno, '1000010000')
    """), {
        "userId": user_id,
        "userName": user_name,
        "userPassword": hashed_pw,
        "userRole": role,
        "userMphone": mphone,
        "defaultRegion": def_region,
        "defaultClubno": def_club
    })
    await db.commit()
    return JSONResponse({"status": "success", "message": "새 사용자가 추가되었습니다."})


@app.post("/userUpdate")
async def user_update(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No or not is_super_admin(request):
        return JSONResponse({"status": "error", "message": "통합관리자만 사용자를 수정할 수 있습니다."}, status_code=403)

    data = await request.json()
    target_no = int(data.get("userNo") or 0)
    user_name = (data.get("userName") or "").strip()
    user_pw = (data.get("userPassword") or "").strip()
    role = (data.get("userRole") or "USER").strip()
    mphone = (data.get("userMphone") or "").strip()
    def_region = int(data.get("defaultRegion") or 0)
    def_club = int(data.get("defaultClubno") or 0)

    if not target_no or not user_name:
        return JSONResponse({"status": "error", "message": "필수 정보가 누락되었습니다."}, status_code=400)

    if user_pw:
        hashed_pw = get_password_hash(user_pw)
        await db.execute(text("""
            UPDATE lionsUser
            SET userName = :userName, userPassword = :userPassword, userRole = :userRole,
                userMphone = :userMphone, defaultRegion = :defaultRegion, defaultClubno = :defaultClubno
            WHERE userNo = :userNo
        """), {
            "userName": user_name, "userPassword": hashed_pw, "userRole": role,
            "userMphone": mphone, "defaultRegion": def_region, "defaultClubno": def_club,
            "userNo": target_no
        })
    else:
        await db.execute(text("""
            UPDATE lionsUser
            SET userName = :userName, userRole = :userRole,
                userMphone = :userMphone, defaultRegion = :defaultRegion, defaultClubno = :defaultClubno
            WHERE userNo = :userNo
        """), {
            "userName": user_name, "userRole": role,
            "userMphone": mphone, "defaultRegion": def_region, "defaultClubno": def_club,
            "userNo": target_no
        })
    await db.commit()
    return JSONResponse({"status": "success", "message": "사용자 정보가 수정되었습니다."})


@app.post("/userDelete/{target_user_no}")
async def user_delete(request: Request, target_user_no: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No or not is_super_admin(request):
        return JSONResponse({"status": "error", "message": "통합관리자만 사용자를 삭제할 수 있습니다."}, status_code=403)

    if int(user_No) == int(target_user_no):
        return JSONResponse({"status": "error", "message": "현재 로그인 중인 본인 계정은 삭제할 수 없습니다."}, status_code=400)

    await db.execute(text("""
        UPDATE lionsUser SET attrib = 'XXXDELXXX'
        WHERE userNo = :userNo
    """), {"userNo": target_user_no})
    await db.commit()
    return JSONResponse({"status": "success", "message": "사용자가 삭제되었습니다."})


# ==========================================
# 앱 로그인(secCode) 활성화/차단 관리 (통합관리자 전용)
# ==========================================
@app.get("/secCodeManage", response_class=HTMLResponse)
async def seccode_manage_page(
    request: Request,
    clubno: str = "",
    circleno: str = "",
    status: str = "",
    q: str = "",
    db: AsyncSession = Depends(get_db)
):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    if not is_super_admin(request):
        raise HTTPException(status_code=403, detail="통합관리자만 접근할 수 있습니다.")

    # 통계 조회
    stat_res = await db.execute(text("""
        SELECT
            COUNT(*) AS totalCnt,
            SUM(CASE WHEN COALESCE(TRIM(memberSeccode), '') != '' THEN 1 ELSE 0 END) AS activeCnt,
            SUM(CASE WHEN COALESCE(TRIM(memberSeccode), '') = '' THEN 1 ELSE 0 END) AS blockedCnt
        FROM lionsMember
    """))
    stats = dict(stat_res.fetchone()._mapping)

    # 중복 secCode 목록 조회
    dup_res = await db.execute(text("""
        SELECT memberSeccode
        FROM lionsMember
        WHERE COALESCE(TRIM(memberSeccode), '') != ''
        GROUP BY memberSeccode
        HAVING COUNT(*) > 1
    """))
    dup_codes = [r[0] for r in dup_res.fetchall()]
    dup_count_res = await db.execute(text("""
        SELECT COUNT(*) FROM lionsMember
        WHERE memberSeccode IN (
              SELECT memberSeccode FROM (
                  SELECT memberSeccode FROM lionsMember
                  WHERE COALESCE(TRIM(memberSeccode), '') != ''
                  GROUP BY memberSeccode HAVING COUNT(*) > 1
              ) AS d
          )
    """))
    stats["dupCnt"] = dup_count_res.scalar_one() or 0

    # 필터 조건에 따른 회원 목록 조회
    sql = """
        SELECT lm.memberNo, lm.memberName, lm.clubNo, lc.clubName, lr.rankTitlekor,
               lm.memberPhone, COALESCE(lm.memberSeccode, '') AS memberSeccode,
               (SELECT GROUP_CONCAT(ci.circleName SEPARATOR ', ')
                FROM circleMember cm
                JOIN lionsCircle ci ON cm.circleNo = ci.circleNo
                WHERE cm.memberNo = lm.memberNo AND cm.attrib = '1000010000'
               ) AS circleNames
        FROM lionsMember lm
        LEFT JOIN lionsClub lc ON lm.clubNo = lc.clubNo
        LEFT JOIN lionsRank lr ON lm.rankNo = lr.rankNo
        WHERE 1=1
    """
    params = {}

    if clubno.strip() != "":
        sql += " AND lm.clubNo = :clubno"
        params["clubno"] = int(clubno)

    if circleno.strip() == "-1":
        sql += """
            AND lm.memberNo NOT IN (
                SELECT memberNo FROM circleMember WHERE attrib = '1000010000'
            )
        """
    elif circleno.strip() != "":
        sql += """
            AND lm.memberNo IN (
                SELECT memberNo FROM circleMember WHERE circleNo = :circleno AND attrib = '1000010000'
            )
        """
        params["circleno"] = int(circleno)

    if status == "ACTIVE":
        sql += " AND COALESCE(TRIM(lm.memberSeccode), '') != ''"
    elif status == "BLOCKED":
        sql += " AND COALESCE(TRIM(lm.memberSeccode), '') = ''"
    elif status == "DUP":
        sql += """
            AND lm.memberSeccode IN (
                SELECT memberSeccode FROM (
                    SELECT memberSeccode FROM lionsMember
                    WHERE COALESCE(TRIM(memberSeccode), '') != ''
                    GROUP BY memberSeccode HAVING COUNT(*) > 1
                ) AS dup_sub
            )
        """

    if q.strip():
        sql += " AND (lm.memberName LIKE :kw OR lm.memberPhone LIKE :kw OR lm.memberSeccode LIKE :kw)"
        params["kw"] = f"%{q.strip()}%"

    sql += " ORDER BY lc.clubName ASC, lm.memberName ASC"
    if not (clubno.strip() or circleno.strip() or status or q.strip()):
        sql += " LIMIT 300"

    m_res = await db.execute(text(sql), params)
    members = []
    dup_set = set(dup_codes)
    for r in m_res.fetchall():
        d = dict(r._mapping)
        d["isDup"] = bool(d["memberSeccode"] and d["memberSeccode"] in dup_set)
        members.append(d)

    club_list = await get_clublist(db)
    circle_list = await get_circlelist(db)

    return templates.TemplateResponse("admin/secCodeManage.html", {
        "request": request,
        "user_No": user_No,
        "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"),
        "user_region": request.session.get("user_Region"),
        "user_clubno": request.session.get("user_Clubno"),
        "stats": stats,
        "members": members,
        "club_list": club_list,
        "circle_list": circle_list,
        "filter_clubno": clubno,
        "filter_circleno": circleno,
        "filter_status": status,
        "filter_q": q
    })


@app.post("/secCodeManageAction")
async def seccode_manage_action(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No or not is_super_admin(request):
        return JSONResponse({"status": "error", "message": "통합관리자만 실행할 수 있습니다."}, status_code=403)

    data = await request.json()
    action = data.get("action")  # clear_selected, restore_selected, clear_duplicates, clear_filter, restore_filter
    member_nos = data.get("memberNos", [])

    try:
        affected = 0
        if action == "clear_selected":
            if not member_nos:
                return JSONResponse({"status": "error", "message": "선택된 회원이 없습니다."}, status_code=400)
            placeholders = ",".join(str(int(m)) for m in member_nos)
            res = await db.execute(text(f"UPDATE lionsMember SET memberSeccode = '' WHERE memberNo IN ({placeholders})"))
            affected = res.rowcount

        elif action == "restore_selected":
            if not member_nos:
                return JSONResponse({"status": "error", "message": "선택된 회원이 없습니다."}, status_code=400)
            placeholders = ",".join(str(int(m)) for m in member_nos)
            res = await db.execute(text(f"""
                UPDATE lionsMember
                SET memberSeccode = REPLACE(COALESCE(memberPhone, ''), '-', '')
                WHERE memberNo IN ({placeholders})
                  AND COALESCE(TRIM(memberPhone), '') != ''
            """))
            affected = res.rowcount

        elif action == "clear_duplicates":
            # 중복 또는 더미 secCode 전체를 공란 처리
            res = await db.execute(text("""
                UPDATE lionsMember
                SET memberSeccode = ''
                WHERE memberSeccode IN (
                    SELECT memberSeccode FROM (
                        SELECT memberSeccode FROM lionsMember
                        WHERE COALESCE(TRIM(memberSeccode), '') != ''
                        GROUP BY memberSeccode HAVING COUNT(*) > 1
                    ) AS dup_tbl
                )
                   OR memberSeccode IN ('01000000000', '0000000000', '01011111111', '01099999999')
            """))
            affected = res.rowcount

        elif action in ("clear_filter", "restore_filter"):
            clubno = (data.get("clubno") or "").strip()
            circleno = (data.get("circleno") or "").strip()
            if not clubno and not circleno:
                return JSONResponse({"status": "error", "message": "일괄 처리를 위해 클럽 또는 써클을 먼저 선택해 주세요."}, status_code=400)

            where_parts = ["1=1"]
            params = {}
            if clubno != "":
                where_parts.append("clubNo = :clubno")
                params["clubno"] = int(clubno)
            if circleno == "-1":
                where_parts.append("memberNo NOT IN (SELECT memberNo FROM circleMember WHERE attrib = '1000010000')")
            elif circleno != "":
                where_parts.append("memberNo IN (SELECT memberNo FROM circleMember WHERE circleNo = :circleno AND attrib = '1000010000')")
                params["circleno"] = int(circleno)

            where_sql = " AND ".join(where_parts)
            if action == "clear_filter":
                res = await db.execute(text(f"UPDATE lionsMember SET memberSeccode = '' WHERE {where_sql}"), params)
            else:
                res = await db.execute(text(f"""
                    UPDATE lionsMember
                    SET memberSeccode = REPLACE(COALESCE(memberPhone, ''), '-', '')
                    WHERE {where_sql} AND COALESCE(TRIM(memberPhone), '') != ''
                """), params)
            affected = res.rowcount
        else:
            return JSONResponse({"status": "error", "message": "알 수 없는 작업입니다."}, status_code=400)

        await db.commit()
        return JSONResponse({
            "status": "success",
            "affected": affected,
            "message": f"총 {affected}명의 앱 로그인(secCode) 설정이 변경되었습니다."
        })
    except Exception as e:
        await db.rollback()
        print("seccode_manage_action error:", e)
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


# ==========================================
# 클럽 회원 회비 납부 및 분납 관리
# ==========================================
@app.get("/clubFee", response_class=HTMLResponse)
async def club_fee_default(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")
    user_clubno = request.session.get("user_Clubno") or 0
    if int(user_clubno) == 0:
        club_list = await get_clublist(db)
        first_club = next((c[0] for c in club_list if c[0] != 0), 1)
        return RedirectResponse(url=f"/clubFee/{first_club}", status_code=303)
    return RedirectResponse(url=f"/clubFee/{user_clubno}", status_code=303)


@app.get("/clubFee/{clubno}", response_class=HTMLResponse)
async def club_fee_manage(request: Request, clubno: int, feeYear: str = "", db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return RedirectResponse(url="/")

    user_Role = request.session.get("user_Role")
    user_clubno = request.session.get("user_Clubno")
    if user_Role != "ADMIN" and int(user_clubno or 0) != clubno:
        raise HTTPException(status_code=403, detail="소속 클럽의 회비만 관리할 수 있습니다.")

    selected_year = feeYear.strip() or get_current_lions_feeyear()
    today_yr = dt.date.today().year
    year_options = [f"{y}-{y+1}" for y in range(today_yr - 2, today_yr + 2)]
    if selected_year not in year_options:
        year_options.insert(0, selected_year)

    # 클럽명 조회
    c_res = await db.execute(text("SELECT clubName FROM lionsClub WHERE clubNo = :clubNo"), {"clubNo": clubno})
    c_row = c_res.fetchone()
    club_name = c_row[0] if c_row else f"클럽 #{clubno}"

    club_list = await get_clublist(db) if user_Role == "ADMIN" else []
    cmembers = await get_clubmemberlist(clubno, db)
    fee_items, due_map, pay_map = await get_club_fee_summary(clubno, selected_year, db)

    # 회원별 항목별 데이터 구축
    member_rows = []
    grand_due = 0
    grand_paid = 0
    paid_full_cnt = 0
    partial_cnt = 0
    unpaid_cnt = 0

    for m in cmembers:
        mno = m[0]
        mname = m[1]
        mphone = m[6] or ""
        mrank = m[21] or m[22] or ""
        item_details = []
        t_due = 0
        t_paid = 0

        for it in fee_items:
            ino = it["itemNo"]
            d_amt = due_map.get((mno, ino), it["defaultAmount"])
            p_info = pay_map.get((mno, ino), {})
            p_amt = p_info.get("paid", 0)
            p_cnt = p_info.get("cnt", 0)
            last_dt = p_info.get("lastDate", "")
            rem_amt = d_amt - p_amt

            t_due += d_amt
            t_paid += p_amt
            item_details.append({
                "itemNo": ino,
                "itemName": it["itemName"],
                "due": d_amt,
                "paid": p_amt,
                "remain": rem_amt,
                "payCnt": p_cnt,
                "lastDate": last_dt
            })

        t_rem = t_due - t_paid
        if t_due == 0:
            status_label = "미설정"
        elif t_rem <= 0:
            status_label = "완납"
            paid_full_cnt += 1
        elif t_paid > 0:
            status_label = "분납중"
            partial_cnt += 1
        else:
            status_label = "미납"
            unpaid_cnt += 1

        grand_due += t_due
        grand_paid += t_paid

        member_rows.append({
            "memberNo": mno,
            "memberName": mname,
            "memberPhone": mphone,
            "rankTitle": mrank,
            "feeItems": item_details,
            "totalDue": t_due,
            "totalPaid": t_paid,
            "totalRemain": t_rem,
            "status": status_label
        })

    grand_remain = grand_due - grand_paid
    pay_rate = round((grand_paid / grand_due) * 100, 1) if grand_due > 0 else 0.0

    return templates.TemplateResponse("myclub/clubFeeManage.html", {
        "request": request,
        "user_No": user_No,
        "user_Name": request.session.get("user_Name"),
        "user_Role": user_Role,
        "user_region": request.session.get("user_Region"),
        "user_clubno": user_clubno,
        "clubno": clubno,
        "club_name": club_name,
        "club_list": club_list,
        "fee_year": selected_year,
        "year_options": year_options,
        "fee_items": fee_items,
        "member_rows": member_rows,
        "grand_due": grand_due,
        "grand_paid": grand_paid,
        "grand_remain": grand_remain,
        "pay_rate": pay_rate,
        "paid_full_cnt": paid_full_cnt,
        "partial_cnt": partial_cnt,
        "unpaid_cnt": unpaid_cnt,
        "today_str": dt.date.today().isoformat()
    })


@app.post("/clubFee/item/add")
async def club_fee_item_add(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)
    data = await request.json()
    clubno = int(data.get("clubNo") or 0)
    fee_year = (data.get("feeYear") or get_current_lions_feeyear()).strip()
    item_name = (data.get("itemName") or "").strip()
    default_amount = int(data.get("defaultAmount") or 0)
    sort_order = int(data.get("sortOrder") or 1)

    if not clubno or not item_name:
        return JSONResponse({"status": "error", "message": "항목명을 입력해 주세요."}, status_code=400)

    await db.execute(text("""
        INSERT INTO clubFeeItem (clubNo, feeYear, itemName, defaultAmount, sortOrder)
        VALUES (:clubNo, :feeYear, :itemName, :defaultAmount, :sortOrder)
    """), {
        "clubNo": clubno, "feeYear": fee_year, "itemName": item_name,
        "defaultAmount": default_amount, "sortOrder": sort_order
    })
    await db.commit()
    return JSONResponse({"status": "success", "message": f"[{item_name}] 회비 항목이 추가되었습니다."})


@app.post("/clubFee/item/delete/{item_no}")
async def club_fee_item_delete(request: Request, item_no: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)

    await db.execute(text("UPDATE clubFeeItem SET attrib = 'XXXDELXXX' WHERE itemNo = :itemNo"), {"itemNo": item_no})
    await db.commit()
    return JSONResponse({"status": "success", "message": "회비 항목이 삭제되었습니다."})


@app.post("/clubFee/applyAll")
async def club_fee_apply_all(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)
    data = await request.json()
    clubno = int(data.get("clubNo") or 0)
    fee_year = (data.get("feeYear") or get_current_lions_feeyear()).strip()

    items_res = await db.execute(text("""
        SELECT itemNo, defaultAmount FROM clubFeeItem
        WHERE clubNo = :clubNo AND feeYear = :feeYear AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"clubNo": clubno, "feeYear": fee_year})
    items = items_res.fetchall()
    cmembers = await get_clubmemberlist(clubno, db)

    cnt = 0
    for m in cmembers:
        mno = m[0]
        for it in items:
            await db.execute(text("""
                INSERT INTO clubMemberFee (clubNo, feeYear, memberNo, itemNo, dueAmount)
                VALUES (:clubNo, :feeYear, :memberNo, :itemNo, :dueAmount)
                ON DUPLICATE KEY UPDATE
                    dueAmount = IF(attrib LIKE '%XXX%', :dueAmount, dueAmount),
                    attrib = '1000010000'
            """), {
                "clubNo": clubno, "feeYear": fee_year, "memberNo": mno,
                "itemNo": it[0], "dueAmount": it[1]
            })
            cnt += 1
    await db.commit()
    return JSONResponse({"status": "success", "message": f"{len(cmembers)}명의 회원에게 기본 회비 항목이 일괄 적용되었습니다."})


@app.get("/clubFee/member/{clubno}/{memberno}")
async def club_fee_member_detail(request: Request, clubno: int, memberno: int, feeYear: str = "", db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)

    selected_year = feeYear.strip() or get_current_lions_feeyear()
    m_res = await db.execute(text("SELECT memberName, memberPhone FROM lionsMember WHERE memberNo = :mno"), {"mno": memberno})
    m_row = m_res.fetchone()
    if not m_row:
        return JSONResponse({"status": "error", "message": "회원을 찾을 수 없습니다."}, status_code=404)

    fee_items, due_map, pay_map = await get_club_fee_summary(clubno, selected_year, db)
    items_out = []
    for it in fee_items:
        ino = it["itemNo"]
        d_amt = due_map.get((memberno, ino), it["defaultAmount"])
        p_amt = pay_map.get((memberno, ino), {}).get("paid", 0)
        items_out.append({
            "itemNo": ino,
            "itemName": it["itemName"],
            "dueAmount": d_amt,
            "paidAmount": p_amt,
            "remainAmount": d_amt - p_amt
        })

    # 분납 / 납부 상세 이력 (분납일자 포함)
    hist_res = await db.execute(text("""
        SELECT p.payNo, p.itemNo, i.itemName, p.payAmount,
               DATE_FORMAT(p.payDate, '%Y-%m-%d') AS payDate,
               p.payMethod, COALESCE(p.memo, '') AS memo
        FROM clubFeePayment p
        JOIN clubFeeItem i ON p.itemNo = i.itemNo
        WHERE p.clubNo = :clubNo AND p.feeYear = :feeYear AND p.memberNo = :memberNo
          AND COALESCE(p.attrib, '') NOT LIKE '%XXX%'
        ORDER BY p.payDate DESC, p.payNo DESC
    """), {"clubNo": clubno, "feeYear": selected_year, "memberNo": memberno})
    payments = [dict(r._mapping) for r in hist_res.fetchall()]

    return JSONResponse({
        "status": "success",
        "feeYear": selected_year,
        "memberNo": memberno,
        "memberName": m_row[0],
        "memberPhone": m_row[1] or "",
        "items": items_out,
        "payments": payments
    })


@app.post("/clubFee/member/saveDue")
async def club_fee_member_save_due(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)
    data = await request.json()
    clubno = int(data.get("clubNo") or 0)
    fee_year = (data.get("feeYear") or get_current_lions_feeyear()).strip()
    memberno = int(data.get("memberNo") or 0)
    dues = data.get("dues", [])  # [{"itemNo": 1, "dueAmount": 300000}, ...]

    for d in dues:
        ino = int(d.get("itemNo"))
        amt = int(d.get("dueAmount") or 0)
        await db.execute(text("""
            INSERT INTO clubMemberFee (clubNo, feeYear, memberNo, itemNo, dueAmount)
            VALUES (:clubNo, :feeYear, :memberNo, :itemNo, :dueAmount)
            ON DUPLICATE KEY UPDATE dueAmount = :dueAmount, attrib = '1000010000'
        """), {
            "clubNo": clubno, "feeYear": fee_year, "memberNo": memberno,
            "itemNo": ino, "dueAmount": amt
        })
    await db.commit()
    return JSONResponse({"status": "success", "message": "회원별 부과 회비가 저장되었습니다."})


@app.post("/clubFee/payment/add")
async def club_fee_payment_add(request: Request, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)
    data = await request.json()
    clubno = int(data.get("clubNo") or 0)
    fee_year = (data.get("feeYear") or get_current_lions_feeyear()).strip()
    memberno = int(data.get("memberNo") or 0)
    item_no = int(data.get("itemNo") or 0)
    pay_amount = int(data.get("payAmount") or 0)
    pay_date = (data.get("payDate") or "").strip()
    pay_method = (data.get("payMethod") or "계좌이체").strip()
    memo = (data.get("memo") or "").strip()

    if not clubno or not memberno or not item_no or pay_amount <= 0 or not pay_date:
        return JSONResponse({"status": "error", "message": "회비 항목, 납부 금액, 납부(분납) 일자를 정확히 입력해 주세요."}, status_code=400)

    await db.execute(text("""
        INSERT INTO clubFeePayment (clubNo, feeYear, memberNo, itemNo, payAmount, payDate, payMethod, memo, regUserNo)
        VALUES (:clubNo, :feeYear, :memberNo, :itemNo, :payAmount, :payDate, :payMethod, :memo, :regUserNo)
    """), {
        "clubNo": clubno, "feeYear": fee_year, "memberNo": memberno, "itemNo": item_no,
        "payAmount": pay_amount, "payDate": pay_date, "payMethod": pay_method,
        "memo": memo, "regUserNo": user_No
    })
    await db.commit()
    return JSONResponse({"status": "success", "message": "납부(분납) 내역이 등록되었습니다."})


@app.post("/clubFee/payment/delete/{pay_no}")
async def club_fee_payment_delete(request: Request, pay_no: int, db: AsyncSession = Depends(get_db)):
    user_No = request.session.get("user_No")
    if not user_No:
        return JSONResponse({"status": "error", "message": "로그인이 필요합니다."}, status_code=401)
    await db.execute(text("UPDATE clubFeePayment SET attrib = 'XXXDELXXX' WHERE payNo = :payNo"), {"payNo": pay_no})
    await db.commit()
    return JSONResponse({"status": "success", "message": "납부 내역이 삭제되었습니다."})

# ==========================================
# 모바일 앱 라우터 등록 (순환 참조 방지를 위해 맨 아래에 위치)
# ==========================================
from phapphub import phapp_router
app.include_router(phapp_router)