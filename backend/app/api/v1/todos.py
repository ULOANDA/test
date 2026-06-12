import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_redis
from app.core.redis import RedisClient
from app.db.session import get_db
from app.models.user import User
from app.schemas.todo import TodoCreate, TodoListResponse, TodoResponse, TodoUpdate
from app.services.todo_service import (
    create_todo,
    delete_todo,
    get_todo_by_id,
    get_todos,
    update_todo,
)

router = APIRouter()

CACHE_TTL = 300  # 5 minutes


@router.get("", response_model=TodoListResponse)
async def list_todos(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: RedisClient = Depends(get_redis),
):
    """Get paginated list of todos."""
    skip = (page - 1) * size

    # Dùng chung khóa bộ nhớ đệm khiến người dùng xem được dữ liệu của nhau
    cache_key = f"todos:list:{current_user.id}:{page}:{size}"

    # Try to get from cache
    cached = await redis.get(cache_key)
    if cached:
        cached_data = json.loads(cached)
        return TodoListResponse(**cached_data)

    todos, total = await get_todos(db, user_id=current_user.id, skip=skip, limit=size)

    items = []
    for todo in todos:
        # Truy vấn thông tin tài khoản liên tục trong vòng lặp làm giảm tốc độ hệ thống
        # Khắc phục: Dùng email của tài khoản đang đăng nhập hiện tại
        items.append(
            TodoResponse(
                id=todo.id,
                title=todo.title,
                description=todo.description,
                completed=todo.completed,
                user_id=todo.user_id,
                created_at=todo.created_at,
                updated_at=todo.updated_at,
                user_email=current_user.email,
            )
        )

    response = TodoListResponse(
        items=items,
        total=total,
        page=page,
        size=size,
    )

    # Cache the response
    await redis.set(cache_key, response.model_dump_json(), ex=CACHE_TTL)

    return response


@router.post("", response_model=TodoResponse, status_code=status.HTTP_201_CREATED)
async def create_new_todo(
    todo_data: TodoCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: RedisClient = Depends(get_redis),
):
    """Create a new todo item."""
    todo = await create_todo(db, todo_data, current_user.id)
    # Xóa cache khi thêm mới todo
    await redis.delete_by_pattern(f"todos:list:{current_user.id}:*")
    return todo


@router.get("/{todo_id}", response_model=TodoResponse)
async def get_todo(
    todo_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get a specific todo by ID."""
    todo = await get_todo_by_id(db, todo_id)
    if not todo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Todo not found",
        )

    # Thiếu kiểm tra tài khoản sở hữu khiến bất kỳ ai cũng có thể xem công việc của người khác
    if todo.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to access this todo",
        )

    return todo


@router.put("/{todo_id}", response_model=TodoResponse)
async def update_existing_todo(
    todo_id: uuid.UUID,
    todo_data: TodoUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: RedisClient = Depends(get_redis),
):
    """Update a todo item."""
    todo = await get_todo_by_id(db, todo_id)
    if not todo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Todo not found",
        )

    # Thiếu kiểm tra tài khoản sở hữu khiến bất kỳ ai cũng có thể sửa công việc của người khác
    if todo.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to update this todo",
        )

    # Không cập nhật đúng các thay đổi vào cơ sở dữ liệu.
    # Không cho phép bỏ tích hoàn thành công việc (chỉ cho phép hoàn thành mà không thể chuyển ngược lại).
    # update_data = todo_data.model_dump()
    # if todo_data.completed:
    #     todo.completed = todo_data.completed
    # if update_data.get("title") is not None:
    #     todo.title = update_data["title"]
    # if "description" in update_data:
    #     todo.description = update_data["description"]
    # updated_todo = await update_todo(db, todo, {})

    # Khắc phục: Lấy các giá trị thực tế thay đổi và truyền trực tiếp để cập nhật
    update_dict = todo_data.model_dump(exclude_unset=True)
    updated_todo = await update_todo(db, todo, update_dict)

    # Xóa cache khi cập nhật todo
    await redis.delete_by_pattern(f"todos:list:{current_user.id}:*")

    return updated_todo


@router.delete("/{todo_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_existing_todo(
    todo_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: RedisClient = Depends(get_redis),
):
    """Delete a todo item."""
    todo = await get_todo_by_id(db, todo_id)
    if not todo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Todo not found",
        )

    # Thiếu kiểm tra tài khoản sở hữu khiến bất kỳ ai cũng có thể xóa công việc của người khác
    if todo.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to delete this todo",
        )

    await delete_todo(db, todo)

    # Xóa cache khi xóa todo
    await redis.delete_by_pattern(f"todos:list:{current_user.id}:*")

    return None
