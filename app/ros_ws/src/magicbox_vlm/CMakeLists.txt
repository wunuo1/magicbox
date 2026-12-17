cmake_minimum_required(VERSION 3.5)
project(magicbox_vlm)

find_package(ament_cmake REQUIRED)

install(DIRECTORY launch
  DESTINATION share/${PROJECT_NAME})

install(PROGRAMS
    scripts/vlm_chat_server
    scripts/run_hobot_llamacpp
  DESTINATION lib/${PROJECT_NAME})

ament_package()
